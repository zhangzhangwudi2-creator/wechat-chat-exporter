"""Windows UIA inspection, visual sender binding, and auto-scroll export."""
from datetime import datetime
import os
from pathlib import Path
import re
import time
import win32gui
from PIL import Image
from .formatters import append_to_combined_file, format_messages
from .ocr_parser import extract_messages_from_image, frames_are_same, merge_messages_dedup
from .sender_resolver import (
    SenderClusterResolver,
    extract_sender_patch_from_row,
    infer_normal_chat_sender,
    parse_title_participants,
    split_uia_text_and_time,
)
from .win32_utils import (
    bring_window_to_front,
    capture_window_content,
    capture_window_content_with_bbox,
    enable_dpi_awareness,
    get_process_name,
    get_safe_scroll_point,
    get_window_under_cursor,
    is_escape_pressed,
    is_f8_pressed,
    is_f9_pressed,
    scroll_window_once,
    send_page_scroll_key,
)

_UI_SKIP_WORDS = {"最小化", "最大化", "还原", "关闭", "更多", "搜索", "置顶", "发送", "发送(S)", "表情", "发送文件", "截图", "语音通话", "视频通话", "文件传输助手"}
_SHELL_IGNORE_WORDS = _UI_SKIP_WORDS | {"聊天记录", "图片", "视频", "语音", "文件"}
_TIME_ONLY_RE = re.compile(r"^(?:昨天\s*|前天\s*|\d{4}年\d{1,2}月\d{1,2}日\s*)?\d{1,2}[:：]\d{2}$")
DEFAULT_EXPORT_DIR = Path(os.environ.get("WECHAT_EXPORTER_DIR", "").strip() or (Path(__file__).resolve().parent.parent / "exports"))


def is_nested_shell_messages(messages: list[dict]) -> bool:
    """Detect if extracted lines are mostly outer [聊天记录] shell cards instead of real chat."""
    lines = [ln.strip() for m in messages for ln in m.get("texts", []) if ln and ln.strip()]
    shell_count = sum(1 for ln in lines if "[聊天记录]" in ln)
    if shell_count == 0:
        return False
    real_lines = [ln for ln in lines if "[聊天记录]" not in ln and ln not in _SHELL_IGNORE_WORDS and not _TIME_ONLY_RE.match(ln)]
    return len(real_lines) < 2


def _rects_close(r1: tuple[int, int, int, int] | None, r2: tuple[int, int, int, int] | None) -> bool:
    if not r1 or not r2:
        return False
    return abs(r1[0] - r2[0]) <= 12 and abs(r1[1] - r2[1]) <= 12 and abs(r1[2] - r2[2]) <= 12 and abs(r1[3] - r2[3]) <= 12


def _rect_inside(inner: tuple[int, int, int, int] | None, outer: tuple[int, int, int, int] | None) -> bool:
    if not inner or not outer:
        return False
    return inner[0] >= outer[0] - 4 and inner[1] >= outer[1] - 4 and inner[2] <= outer[2] + 4 and inner[3] <= outer[3] + 4


def try_read_uia_messages(hwnd: int) -> list[dict]:
    """Read visible WeChat 4.x text and bounding rects via UIA without losing duplicates."""
    if not hwnd or not win32gui.IsWindow(hwnd):
        return []
    try:
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            root = auto.ControlFromHandle(hwnd)
            win_title = (win32gui.GetWindowText(hwnd) or "").strip()
            queue, visited, items = [root], 0, []
            last_text, last_rect = None, None
            while queue and visited < 5000:
                ctrl = queue.pop(0)
                visited += 1
                cls = getattr(ctrl, "ClassName", "") or ""
                ctype = getattr(ctrl, "ControlTypeName", "") or ""
                name = (getattr(ctrl, "Name", "") or "").strip()
                if not name and cls == "mmui::ChatTextItemView":
                    try:
                        name = (ctrl.GetValuePattern().Value or "").strip()
                    except Exception:
                        pass
                rect_t = None
                try:
                    rc = ctrl.BoundingRectangle
                    rect_t = (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
                    if rc.right <= rc.left or rc.bottom <= rc.top:
                        continue
                except Exception:
                    pass
                if name and name not in _UI_SKIP_WORDS and name != win_title:
                    if cls == "mmui::ChatTextItemView" or ctype in {"TextControl", "ListItemControl"}:
                        is_nested_dup = last_text is not None and ctype != "ListItemControl" and _rect_inside(rect_t, last_rect) and (name == last_text or name in last_text)
                        if not is_nested_dup and not (name == last_text and _rects_close(rect_t, last_rect)):
                            body, ts = split_uia_text_and_time(name)
                            items.append({"sender": "", "time": ts, "texts": [body or name], "_rect": rect_t})
                            last_text, last_rect = name, rect_t
                try:
                    queue.extend(ctrl.GetChildren())
                except Exception:
                    pass
        if len(items) >= 2 and sum(len(m["texts"][0]) for m in items) >= 6:
            return items
    except Exception:
        return []
    return []


def _bind_page_senders(msgs: list[dict], img: Image.Image, bbox: tuple[int, int, int, int], title: str, resolver: SenderClusterResolver, is_merged_chat: bool) -> None:
    import numpy as np
    img_gray = np.asarray(img.convert("L"), dtype=np.float32)
    cap_l, cap_t, _, _ = bbox
    for m in msgs:
        rect = m.get("_rect")
        if not rect:
            continue
        rel_rect = (rect[0] - cap_l, rect[1] - cap_t, rect[2] - cap_l, rect[3] - cap_t)
        if is_merged_chat:
            cid = resolver.register_patch(extract_sender_patch_from_row(img_gray, rel_rect))
            if cid is not None:
                m["_cluster_id"] = cid
        else:
            m["sender"] = infer_normal_chat_sender(img, rel_rect, title)


def _is_window_gone_error(hwnd: int, exc: Exception) -> bool:
    s = str(exc)
    return (not win32gui.IsWindow(hwnd)) or ("1400" in s) or ("无效的窗口句柄" in s)


def _step_scroll_recover(hwnd: int, stall_count: int, direction: str, notches: int, anchor_pos: tuple[int, int] | None) -> bool:
    if stall_count == 1:
        bring_window_to_front(hwnd)
        scroll_window_once(hwnd, direction=direction, notches=max(12, notches * 2), anchor_pos=anchor_pos)
        time.sleep(0.65)
        return True
    if stall_count == 2:
        bring_window_to_front(hwnd)
        send_page_scroll_key(hwnd, direction=direction)
        scroll_window_once(hwnd, direction=direction, notches=16, anchor_pos=anchor_pos)
        time.sleep(0.85)
        return True
    if stall_count == 3:
        bring_window_to_front(hwnd)
        scroll_window_once(hwnd, direction=direction, notches=24, anchor_pos=anchor_pos)
        time.sleep(0.85)
        return True
    return False


def export_window_chat(hwnd, title, direction="down", engine_mode="auto", max_pages=1500, save_frames=False, stop_flag=None, log_fn=None, output_dir=None, anchor_pos=None, combined_file=None, export_format="txt") -> dict:
    """Scroll a WeChat window, bind senders, recover from stalls, and export merged chat."""
    enable_dpi_awareness()
    out_dir = Path(output_dir) if output_dir else DEFAULT_EXPORT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_title = (re.sub(r'[\\/:*?"<>|\s]+', "_", title).strip("_") or "wechat_chat")[:60]
    frames_dir = out_dir / f"frames_{safe_title}_{stamp}" if save_frames else None
    if frames_dir:
        frames_dir.mkdir(parents=True, exist_ok=True)
    use_uia = (engine_mode == "uia") or (engine_mode == "auto" and bool(try_read_uia_messages(hwnd)))
    engine_used = "UIA" if use_uia else "RapidOCR"
    is_merged_chat = (parse_title_participants(title) is not None) or ("聊天记录" in (title or ""))
    resolver = SenderClusterResolver(title)
    pages_msgs, prev_img, prev_uia_sig, prev_ocr_sig = [], None, None, None
    stall_count, notches, stop_reason = 0, 8, "max_pages"
    for page in range(max_pages):
        if (stop_flag and stop_flag.is_set()) or is_escape_pressed():
            stop_reason = "stopped"
            if log_fn:
                log_fn("收到停止指令或 ESC，提前结束抓取。")
            break
        if not win32gui.IsWindow(hwnd):
            stop_reason = "window_closed"
            if log_fn:
                log_fn(f"目标窗口已关闭，正在保存已抓的 {len(pages_msgs)} 屏记录...")
            break
        try:
            img, bbox = capture_window_content_with_bbox(hwnd, ensure_front=(page == 0 or stall_count > 0))
            if frames_dir:
                img.save(frames_dir / f"page_{page + 1:03d}.png")
            if use_uia:
                msgs = try_read_uia_messages(hwnd)
                if not msgs and (not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd)):
                    stop_reason = "window_closed"
                    break
                if msgs:
                    _bind_page_senders(msgs, img, bbox, title, resolver, is_merged_chat)
                uia_sig = tuple((m.get("time", ""), tuple(m.get("texts", [])), m.get("_rect")) for m in msgs)
                ocr_sig = None
            else:
                msgs = extract_messages_from_image(img, title=title, resolver=resolver)
                uia_sig, ocr_sig = None, tuple((m.get("time", ""), tuple(m.get("texts", []))) for m in msgs)
        except Exception as exc:
            if _is_window_gone_error(hwnd, exc):
                stop_reason = "window_closed"
                break
            raise
        stalled = (prev_uia_sig is not None and uia_sig == prev_uia_sig) if use_uia else (
            prev_img is not None and (frames_are_same(prev_img, img) or (prev_ocr_sig is not None and bool(ocr_sig) and ocr_sig == prev_ocr_sig))
        )
        if stalled:
            stall_count += 1
            try:
                if _step_scroll_recover(hwnd, stall_count, direction, notches, anchor_pos):
                    continue
            except Exception as exc:
                if _is_window_gone_error(hwnd, exc):
                    stop_reason = "window_closed"
                    break
                raise
            stop_reason = "bottom"
            break
        stall_count = 0
        if pages_msgs and len(msgs) >= 4:
            base_m, next_m = (msgs, pages_msgs[-1]) if direction == "up" else (pages_msgs[-1], msgs)
            delta_cnt = len(merge_messages_dedup(base_m, next_m)) - len(base_m)
            notches = min(16, notches + 2) if delta_cnt <= 1 else (max(5, notches - 2) if delta_cnt >= len(msgs) else notches)
        pages_msgs.append(msgs)
        prev_img, prev_uia_sig, prev_ocr_sig = img, uia_sig, ocr_sig
        if log_fn:
            log_fn(f"[{engine_used}] 第 {page + 1} 屏识别 {len(msgs)} 条")
        try:
            scroll_window_once(hwnd, direction=direction, notches=notches, anchor_pos=anchor_pos)
        except Exception as exc:
            if _is_window_gone_error(hwnd, exc):
                stop_reason = "window_closed"
                break
            raise
        time.sleep(0.45)
    label_map = resolver.resolve_all_labels()
    for p_msgs in pages_msgs:
        for m in p_msgs:
            if not m.get("sender") and m.get("_cluster_id") is not None:
                m["sender"] = label_map.get(m["_cluster_id"], "")
            m.pop("_cluster_id", None)
            m.pop("_rect", None)
    merged = []
    for p_msgs in (list(reversed(pages_msgs)) if direction == "up" else pages_msgs):
        merged = merge_messages_dedup(merged, p_msgs)
    content, ext = format_messages(merged, export_format=export_format, title=title)
    is_shell = is_nested_shell_messages(merged)
    out_path = out_dir / f"{safe_title}_{stamp}.{ext}"
    out_path.write_text(content, encoding="utf-8")
    fmt = (export_format or "txt").strip().lower()
    comb_name = "all_merged_exports.jsonl" if fmt == "json" else ("all_merged_exports.md" if fmt in {"md", "markdown"} else "all_merged_exports.txt")
    comb_path = Path(combined_file) if combined_file else (out_dir / comb_name)
    if not is_shell and merged:
        append_to_combined_file(comb_path, title, merged, export_format=export_format)
    senders = list(dict.fromkeys(m["sender"] for m in merged if m.get("sender")))
    return {"output_file": str(out_path), "combined_file": str(comb_path), "message_count": len(merged), "pages": len(pages_msgs), "engine_used": engine_used, "frames_dir": str(frames_dir) if frames_dir else "", "is_shell_warning": is_shell, "stop_reason": stop_reason, "senders": senders}
