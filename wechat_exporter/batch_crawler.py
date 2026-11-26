"""Automated batch crawler for nested WeChat [聊天记录] cards (F9) and open popups."""
import time
import numpy as np
import win32api
import win32con
import win32gui
import win32process
from PIL import Image
from .ocr_parser import frames_are_same
from .uia_capture import (
    bring_window_to_front,
    capture_window_content_with_bbox,
    export_window_chat,
    get_process_name,
    is_escape_pressed,
    is_nested_shell_messages,
    scroll_window_once,
    try_read_uia_messages,
)

_WECHAT_PROCS = {"weixin.exe", "wechat.exe"}
_MAIN_TITLES = {"微信", "WeChat"}


def list_visible_wechat_windows() -> list[tuple[int, str]]:
    """Return all visible top-level WeChat windows as (hwnd, title)."""
    wins: list[tuple[int, str]] = []

    def _cb(hwnd: int, _) -> None:
        if not win32gui.IsWindowVisible(hwnd):
            return
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if get_process_name(pid).lower() in _WECHAT_PROCS:
            wins.append((hwnd, (win32gui.GetWindowText(hwnd) or "").strip()))

    win32gui.EnumWindows(_cb, None)
    return wins


def list_open_chat_record_windows(exclude_hwnds: set[int] | None = None) -> list[tuple[int, str]]:
    """Return visible opened chat-record popup windows."""
    ex = exclude_hwnds or set()
    return [
        (h, t)
        for h, t in list_visible_wechat_windows()
        if h not in ex and t not in _MAIN_TITLES and "聊天记录" in t
    ]


def _click_at(x: int, y: int) -> None:
    win32api.SetCursorPos((int(x), int(y)))
    time.sleep(0.05)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.03)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


def close_popup_window(hwnd: int, protected_hwnds: set[int]) -> bool:
    """Safely close a temporary popup window without sending ESC or touching protected windows."""
    if not hwnd or hwnd in protected_hwnds or not win32gui.IsWindow(hwnd):
        return False
    title = (win32gui.GetWindowText(hwnd) or "").strip()
    if title in _MAIN_TITLES:
        return False
    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    for _ in range(10):
        time.sleep(0.1)
        if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
            return True
    try:
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            root = auto.ControlFromHandle(hwnd)
            queue, visited = [root], 0
            while queue and visited < 500:
                ctrl = queue.pop(0)
                visited += 1
                if (getattr(ctrl, "Name", "") or "").strip() == "关闭":
                    rc = ctrl.BoundingRectangle
                    if rc.right > rc.left and rc.bottom > rc.top:
                        bring_window_to_front(hwnd)
                        _click_at((rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2)
                        time.sleep(0.25)
                        return not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd)
                try:
                    queue.extend(ctrl.GetChildren())
                except Exception:
                    pass
    except Exception:
        pass
    return not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd)


def is_chat_record_card_name(name: str, win_title: str = "") -> bool:
    """Return True if control text looks like a clickable [聊天记录] card."""
    s = (name or "").strip()
    if not s or s == win_title or s == "聊天记录":
        return False
    if "[聊天记录]" in s:
        return True
    return "聊天记录" in s and len(s) >= 4


def _find_visual_bubble_x(img: Image.Image, row_rect: tuple[int, int, int, int], cap_bbox: tuple[int, int, int, int]) -> int | None:
    """Find visual center x of a card bubble inside row_rect, excluding left/right avatars."""
    cap_l, cap_t, _, _ = cap_bbox
    rx1, ry1, rx2, ry2 = row_rect
    x1 = max(0, rx1 - cap_l + 55)
    x2 = min(img.width, rx2 - cap_l - 55)
    y1 = max(0, ry1 - cap_t + 4)
    y2 = min(img.height, ry2 - cap_t - 4)
    if x2 - x1 < 40 or y2 - y1 < 14:
        return None
    crop = np.asarray(img.convert("L"), dtype=np.float32)[y1:y2, x1:x2]
    bg = float(np.median(crop))
    xs = np.where((np.abs(crop - bg) > 10.0).any(axis=0))[0]
    if len(xs) < 20:
        return None
    return cap_l + x1 + int((int(xs[0]) + int(xs[-1])) // 2)


def _card_thumb(img: Image.Image, row_rect: tuple[int, int, int, int], cap_bbox: tuple[int, int, int, int]) -> np.ndarray | None:
    cap_l, cap_t, _, _ = cap_bbox
    x1, y1 = max(0, row_rect[0] - cap_l), max(0, row_rect[1] - cap_t)
    x2, y2 = min(img.width, row_rect[2] - cap_l), min(img.height, row_rect[3] - cap_t)
    if x2 - x1 < 20 or y2 - y1 < 10:
        return None
    patch = img.crop((x1, y1, x2, y2)).convert("L").resize((32, 16), Image.Resampling.BILINEAR)
    return np.asarray(patch, dtype=np.float32)


def _dedup_rects(raw_cards: list[dict]) -> list[dict]:
    kept: list[dict] = []
    for c in sorted(raw_cards, key=lambda x: (0 if x["ctype"] == "ListItemControl" else 1, x["rect"][1], x["rect"][0])):
        r = c["rect"]
        if any(abs(r[0] - k["rect"][0]) <= 15 and abs(r[1] - k["rect"][1]) <= 15 and abs(r[2] - k["rect"][2]) <= 15 and abs(r[3] - k["rect"][3]) <= 15 for k in kept):
            continue
        kept.append(c)
    kept.sort(key=lambda x: (x["rect"][1], x["rect"][0]))
    return kept


def find_chat_record_cards_uia(hwnd: int, anchor_pos: tuple[int, int] | None = None, img: Image.Image | None = None, cap_bbox: tuple[int, int, int, int] | None = None) -> list[dict]:
    """Find visible clickable [聊天记录] cards inside a WeChat window."""
    if not hwnd or not win32gui.IsWindow(hwnd):
        return []
    win_title = (win32gui.GetWindowText(hwnd) or "").strip()
    wl, wt, wr, wb = win32gui.GetWindowRect(hwnd)
    is_main = win_title in _MAIN_TITLES
    min_x = wl + min(260, int((wr - wl) * 0.28)) if is_main else wl
    min_y, max_y = wt + 55, wb - (130 if is_main else 12)
    raw_cards: list[dict] = []
    try:
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            queue, visited = [auto.ControlFromHandle(hwnd)], 0
            while queue and visited < 5000:
                ctrl = queue.pop(0)
                visited += 1
                ctype = getattr(ctrl, "ControlTypeName", "") or ""
                name = (getattr(ctrl, "Name", "") or "").strip()
                try:
                    rc = ctrl.BoundingRectangle
                    rect = (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
                    w, h = rect[2] - rect[0], rect[3] - rect[1]
                    if w <= 0 or h <= 0:
                        continue
                except Exception:
                    rect, w, h = (0, 0, 0, 0), 0, 0
                if rect[0] >= min_x and rect[1] >= min_y and rect[3] <= max_y and w >= 80 and 24 <= h <= 320:
                    if is_chat_record_card_name(name, win_title) and ctype in {"ListItemControl", "TextControl", "PaneControl", "GroupControl", "ButtonControl"}:
                        raw_cards.append({"name": name, "rect": rect, "ctype": ctype})
                try:
                    queue.extend(ctrl.GetChildren())
                except Exception:
                    pass
    except Exception:
        return []
    cards = _dedup_rects(raw_cards)
    for c in cards:
        r = c["rect"]
        cy, cw = (r[1] + r[3]) // 2, r[2] - r[0]
        vis_x = _find_visual_bubble_x(img, r, cap_bbox) if img is not None and cap_bbox is not None else None
        xs = ([vis_x] if vis_x is not None else []) + [r[0] + int(cw * 0.30), r[0] + int(cw * 0.70), (r[0] + r[2]) // 2]
        c["click_pts"] = [(x, cy) for x in dict.fromkeys(xs)]
        c["thumb"] = _card_thumb(img, r, cap_bbox) if img is not None and cap_bbox is not None else None
    return cards


def card_matches(a: dict, b: dict) -> bool:
    if a.get("name") != b.get("name"):
        return False
    ta, tb = a.get("thumb"), b.get("thumb")
    if ta is not None and tb is not None:
        return float(np.mean(np.abs(ta - tb))) < 10.0
    return True


def find_new_cards_start_index(processed_tail: list[dict], visible_cards: list[dict]) -> int:
    """Return slice start index in visible_cards skipping suffix overlap with processed_tail."""
    max_k = min(len(processed_tail), len(visible_cards))
    for k in range(max_k, 0, -1):
        if all(card_matches(processed_tail[-k + i], visible_cards[i]) for i in range(k)):
            return k
    return 0


def click_card_and_wait_popup(parent_hwnd: int, card: dict, before_hwnds: set[int], stop_flag=None) -> tuple[int, str] | None:
    """Click candidate points on a card and wait for a new WeChat popup window."""
    bring_window_to_front(parent_hwnd)
    for px, py in card.get("click_pts", [])[:3]:
        if (stop_flag and stop_flag.is_set()) or is_escape_pressed():
            return None
        _click_at(px, py)
        for _ in range(9):
            time.sleep(0.12)
            if (stop_flag and stop_flag.is_set()) or is_escape_pressed():
                return None
            for h, t in list_visible_wechat_windows():
                if h not in before_hwnds and h != parent_hwnd:
                    return (h, t)
    return None


def crawl_nested_chat_cards(hwnd: int, title: str, direction: str = "down", engine_mode: str = "auto", anchor_pos=None, stop_flag=None, log_fn=None, output_dir=None, combined_file=None, export_format: str = "txt", max_depth: int = 3, max_cards: int = 60, _depth: int = 0, _protected: set[int] | None = None, _stats: dict | None = None) -> dict:
    """Recursively open all [聊天记录] cards in hwnd, export leaf chats, and close popups."""
    if _protected is None:
        _protected = {h for h, _ in list_visible_wechat_windows()} | {hwnd}
    if _stats is None:
        _stats = {"exported_segments": 0, "total_messages": 0, "skipped_cards": 0, "stop_reason": "done", "details": []}
    processed, prev_img, prev_cards_sig, stall = [], None, None, 0
    for page_idx in range(60):
        if (stop_flag and stop_flag.is_set()) or is_escape_pressed():
            _stats["stop_reason"] = "stopped"
            break
        if not win32gui.IsWindow(hwnd) or _stats["exported_segments"] >= max_cards:
            break
        try:
            img, cap_bbox = capture_window_content_with_bbox(hwnd, ensure_front=True)
        except Exception:
            break
        visible = find_chat_record_cards_uia(hwnd, anchor_pos=anchor_pos if _depth == 0 else None, img=img, cap_bbox=cap_bbox)
        if page_idx == 0 and _depth == 0 and not visible:
            leaf_msgs = try_read_uia_messages(hwnd)
            if leaf_msgs and not is_nested_shell_messages(leaf_msgs):
                if log_fn:
                    log_fn("当前窗口本身就是聊天记录正文，自动切换为单窗完整抓取...")
                res = export_window_chat(hwnd, title, direction=direction, engine_mode=engine_mode, max_pages=1500, stop_flag=stop_flag, log_fn=log_fn, output_dir=output_dir, anchor_pos=anchor_pos, combined_file=combined_file, export_format=export_format)
                _stats["exported_segments"] += 1
                _stats["total_messages"] += res["message_count"]
                _stats["details"].append({"title": title, "count": res["message_count"], "senders": res.get("senders", [])})
                return _stats
        start_idx = find_new_cards_start_index(processed, visible)
        for card in visible[start_idx:]:
            if (stop_flag and stop_flag.is_set()) or is_escape_pressed() or _stats["exported_segments"] >= max_cards:
                _stats["stop_reason"] = "stopped" if ((stop_flag and stop_flag.is_set()) or is_escape_pressed()) else "max_cards"
                break
            before = {h for h, _ in list_visible_wechat_windows()}
            popup = click_card_and_wait_popup(hwnd, card, before, stop_flag=stop_flag)
            if popup is None:
                _stats["skipped_cards"] += 1
                processed.append(card)
                continue
            ch_hwnd, ch_title = popup
            time.sleep(0.45)
            ch_msgs, ch_cards = try_read_uia_messages(ch_hwnd), find_chat_record_cards_uia(ch_hwnd)
            is_shell = is_nested_shell_messages(ch_msgs) or (len(ch_cards) >= 1 and len(ch_msgs) <= len(ch_cards) + 1)
            if is_shell and _depth + 1 < max_depth:
                if log_fn:
                    log_fn(f"📂 发现嵌套壳子 [{ch_title or card['name']}]，进入第 {_depth + 2} 层连抓...")
                crawl_nested_chat_cards(ch_hwnd, ch_title, direction="down", engine_mode=engine_mode, stop_flag=stop_flag, log_fn=log_fn, output_dir=output_dir, combined_file=combined_file, export_format=export_format, max_depth=max_depth, max_cards=max_cards, _depth=_depth + 1, _protected=_protected, _stats=_stats)
            else:
                res = export_window_chat(ch_hwnd, ch_title or card["name"], direction="down", engine_mode=engine_mode, max_pages=1500, stop_flag=stop_flag, log_fn=log_fn, output_dir=output_dir, combined_file=combined_file, export_format=export_format)
                _stats["exported_segments"] += 1
                _stats["total_messages"] += res["message_count"]
                _stats["details"].append({"title": ch_title or card["name"], "count": res["message_count"], "senders": res.get("senders", [])})
            close_popup_window(ch_hwnd, _protected)
            time.sleep(0.3)
            if win32gui.IsWindow(hwnd):
                bring_window_to_front(hwnd)
            processed.append(card)
        if _stats["stop_reason"] != "done" or not win32gui.IsWindow(hwnd):
            break
        cards_sig = tuple((c["name"], c["rect"]) for c in visible)
        if prev_img is not None and (frames_are_same(prev_img, img) or (prev_cards_sig is not None and cards_sig == prev_cards_sig)):
            stall += 1
            if stall == 1:
                try:
                    scroll_window_once(hwnd, direction=direction, notches=16, anchor_pos=anchor_pos if _depth == 0 else None)
                except Exception:
                    break
                time.sleep(0.55)
                continue
            break
        stall = 0
        prev_img, prev_cards_sig = img, cards_sig
        try:
            scroll_window_once(hwnd, direction=direction, notches=8, anchor_pos=anchor_pos if _depth == 0 else None)
        except Exception:
            break
        time.sleep(0.45)
    return _stats


def scan_open_chat_record_windows(engine_mode: str = "auto", stop_flag=None, log_fn=None, output_dir=None, combined_file=None, export_format: str = "txt", exclude_hwnds: set[int] | None = None) -> dict:
    """Export all currently opened chat-record popup windows sequentially."""
    stats = {"exported_segments": 0, "total_messages": 0, "skipped_cards": 0, "stop_reason": "done", "details": []}
    for h, t in list_open_chat_record_windows(exclude_hwnds=exclude_hwnds):
        if (stop_flag and stop_flag.is_set()) or is_escape_pressed():
            stats["stop_reason"] = "stopped"
            break
        bring_window_to_front(h)
        time.sleep(0.25)
        if is_nested_shell_messages(try_read_uia_messages(h)):
            stats["skipped_cards"] += 1
            continue
        res = export_window_chat(h, t, direction="down", engine_mode=engine_mode, max_pages=1500, stop_flag=stop_flag, log_fn=log_fn, output_dir=output_dir, combined_file=combined_file, export_format=export_format)
        stats["exported_segments"] += 1
        stats["total_messages"] += res["message_count"]
        stats["details"].append({"title": t, "count": res["message_count"], "senders": res.get("senders", [])})
    return stats
