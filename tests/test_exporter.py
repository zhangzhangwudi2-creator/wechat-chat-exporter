"""Self-contained offline verification and regression test suite."""
import importlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
from unittest.mock import patch
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from wechat_exporter import batch_crawler, cli, uia_capture  # noqa: E402
from wechat_exporter.formatters import append_to_combined_file, format_messages  # noqa: E402
from wechat_exporter.ocr_parser import (  # noqa: E402
    extract_messages_from_image,
    format_messages_text,
    frames_are_same,
    merge_messages_dedup,
)
from wechat_exporter.sender_resolver import (  # noqa: E402
    SenderClusterResolver,
    extract_sender_patch_from_row,
    parse_title_participants,
)


def _load_test_font(size: int = 16):
    for cand in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\arial.ttf"):
        if Path(cand).is_file():
            try:
                return ImageFont.truetype(cand, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _build_synthetic_chat_image() -> tuple[Image.Image, list[tuple[int, int, int, int]]]:
    """Render a realistic synthetic WeChat 4.x merged chat screenshot (A & Bob)."""
    w, h = 560, 620
    img = Image.new("RGB", (w, h), (247, 247, 247))
    draw = ImageDraw.Draw(img)
    f_title = _load_test_font(18)
    f_meta = _load_test_font(13)
    f_body = _load_test_font(16)

    draw.text((16, 48), "A与Bob的聊天记录", fill=(25, 25, 25), font=f_title)
    draw.line([(0, 84), (w, 84)], fill=(230, 230, 230), width=1)

    rows_spec = [
        ("A", "2026年1月15日 20:25", "你好呀", True, (90, 165)),
        ("A", "2026年1月15日 20:26", "周末有空吗", False, (165, 240)),
        ("Bob", "2026年1月15日 20:30", "有空的", True, (240, 315)),
        ("A", "2026年1月15日 20:31", "一起去喝咖啡", True, (315, 390)),
        ("Bob", "2026年1月15日 20:32", "没问题", True, (390, 465)),
    ]
    rects = []
    for sender, ts, body, show_av, (ry1, ry2) in rows_spec:
        if show_av:
            av_color = (70, 140, 210) if sender == "A" else (210, 130, 70)
            draw.rectangle([12, ry1 + 10, 46, ry1 + 44], fill=av_color)
        draw.text((54, ry1 + 10), sender, fill=(150, 150, 150), font=f_meta)
        draw.text((395, ry1 + 10), ts, fill=(150, 150, 150), font=f_meta)
        draw.text((54, ry1 + 34), body, fill=(30, 30, 30), font=f_body)
        draw.line([(54, ry2 - 2), (w - 16, ry2 - 2)], fill=(235, 235, 235), width=1)
        rects.append((0, ry1, w, ry2))
    return img, rects


def test_synthetic_screenshot_and_uia_sender_binding() -> None:
    """Verify full OCR sender extraction and UIA row-rect visual clustering on synthetic chat."""
    img, rects = _build_synthetic_chat_image()
    msgs = extract_messages_from_image(img, title="A与Bob的聊天记录")
    formatted = format_messages_text(msgs)
    assert "A: 你好呀" in formatted, f"Missing 'A: 你好呀' in:\n{formatted}"
    assert "Bob: 有空的" in formatted, f"Missing 'Bob: 有空的' in:\n{formatted}"
    assert "A: 一起去喝咖啡" in formatted, f"Missing 'A: 一起去喝咖啡' in:\n{formatted}"

    gray = np.asarray(img.convert("L"), dtype=np.float32)
    res = SenderClusterResolver("A与Bob的聊天记录")
    cids = [res.register_patch(extract_sender_patch_from_row(gray, r)) for r in rects]
    labels = res.resolve_all_labels()
    got = [labels.get(c, "") for c in cids]
    assert got == ["A", "A", "Bob", "A", "Bob"], f"Unexpected bound senders: {got}"
    print("PASS: test_synthetic_screenshot_and_uia_sender_binding")


def test_kaomoji_and_no_speaker3_leak() -> None:
    """Verify kaomoji participant mapping and zero '发言人3' leak on extra noisy clusters."""
    img, rects = _build_synthetic_chat_image()
    gray = np.asarray(img.convert("L"), dtype=np.float32)
    bob_patch = extract_sender_patch_from_row(gray, rects[2])
    a_patch = extract_sender_patch_from_row(gray, rects[0])

    kaomoji_patch = np.zeros((12, 46), dtype=bool)
    kaomoji_patch[2:10, 2:6] = True
    kaomoji_patch[2:10, 40:44] = True
    kaomoji_patch[6:9, 18:28] = True

    res_kao = SenderClusterResolver("✧'ω'✧与Bob的聊天记录")
    c_bob = res_kao.register_patch(bob_patch)
    c_kao = res_kao.register_patch(kaomoji_patch)
    labels_kao = res_kao.resolve_all_labels()
    assert labels_kao[c_bob] == "Bob" and labels_kao[c_kao] == "✧'ω'✧"

    noise_patch = np.zeros((10, 24), dtype=bool)
    noise_patch[1:9, 1:23] = True
    res_noise = SenderClusterResolver("A与Bob的聊天记录")
    res_noise.register_patch(a_patch)
    res_noise.register_patch(bob_patch)
    c_noise = res_noise.register_patch(noise_patch)
    labels_noise = res_noise.resolve_all_labels()
    assert not labels_noise[c_noise].startswith("发言人"), f"Leaked placeholder sender: {labels_noise}"
    print("PASS: test_kaomoji_and_no_speaker3_leak")


def test_merge_dedup_and_boundary_sender_tolerance() -> None:
    """Verify overlap dedup, boundary sender mismatch tolerance, and backfill."""
    existing = [
        {"sender": "Alice", "time": "2026年1月15日 20:25", "texts": ["第一句"]},
        {"sender": "Bob", "time": "2026年1月15日 20:26", "texts": ["第二句"]},
    ]
    incoming = [
        {"sender": "Alice", "time": "2026年1月15日20:25", "texts": ["第一句"]},
        {"sender": "Bob", "time": "2026年1月15日 20:26", "texts": ["第二句"]},
        {"sender": "Alice", "time": "2026年1月15日 20:27", "texts": ["第三句"]},
    ]
    # Even if incoming[0] clipped/mismatched sender to Alice while existing[0] was Alice or Bob:
    ex2 = [{"sender": "Bob", "time": "2026年1月15日 20:25", "texts": ["第一句"]}, existing[1]]
    merged = merge_messages_dedup(ex2, incoming)
    assert len(merged) == 3 and merged[0]["sender"] == "Bob" and merged[2]["texts"] == ["第三句"]

    f1 = [{"sender": "", "time": "2026年1月15日 20:30", "texts": ["你好"]}]
    f2 = [{"sender": "Alice", "time": "2026年1月15日20:30", "texts": ["你好"]}, {"sender": "Bob", "time": "2026年1月15日 20:31", "texts": ["早"]}]
    backfilled = merge_messages_dedup(f1, f2)
    assert backfilled[0]["sender"] == "Alice" and len(backfilled) == 2
    print("PASS: test_merge_dedup_and_boundary_sender_tolerance")


def test_frames_are_same_and_duplicate_preservation() -> None:
    """Verify small white-bg text scroll detection and consecutive identical short messages."""
    im1 = Image.new("RGB", (550, 700), "white")
    ImageDraw.Draw(im1).text((60, 120), "hello line 1", fill=(30, 30, 30))
    im2 = Image.new("RGB", (550, 700), "white")
    ImageDraw.Draw(im2).text((60, 260), "hello line 2", fill=(30, 30, 30))
    assert frames_are_same(im1, im1.copy()) is True
    assert frames_are_same(im1, im2) is False

    f1 = [{"sender": "", "time": "", "texts": ["哈哈"]}, {"sender": "", "time": "", "texts": ["哈哈"]}, {"sender": "", "time": "", "texts": ["好的"]}]
    f2 = [{"sender": "", "time": "", "texts": ["哈哈"]}, {"sender": "", "time": "", "texts": ["好的"]}, {"sender": "", "time": "", "texts": ["明天见"]}]
    assert [m["texts"][0] for m in merge_messages_dedup(f1, f2)] == ["哈哈", "哈哈", "好的", "明天见"]
    print("PASS: test_frames_are_same_and_duplicate_preservation")


def test_animated_sticker_and_long_chat_past_80_pages() -> None:
    """Verify UIA stops on animated sticker frames and recovers past 80 pages after stalls."""
    rng = np.random.default_rng(7)
    static_msgs = [
        {"sender": "", "time": "2026年1月15日 18:20", "texts": ["动画表情"], "_rect": (0, 100, 540, 220)},
        {"sender": "", "time": "2026年1月15日 18:22", "texts": ["到家了吗"], "_rect": (0, 230, 540, 300)},
    ]
    st_anim = {"calls": 0}

    def fake_cap_anim(hwnd, crop_top=58, crop_right=16, ensure_front=True):
        st_anim["calls"] += 1
        return Image.fromarray(rng.integers(0, 255, size=(700, 540, 3), dtype=np.uint8)), (0, 0, 540, 700)

    def fake_uia_anim(hwnd):
        if st_anim["calls"] <= 4:
            return [{"sender": "", "time": "2026年1月15日 18:10", "texts": [f"line_{st_anim['calls']}"], "_rect": (0, 100, 540, 200)}]
        return [dict(m) for m in static_msgs]

    with tempfile.TemporaryDirectory(prefix="wx_exp_anim_") as tmp:
        out_dir = Path(tmp)
        with patch.object(uia_capture, "capture_window_content_with_bbox", side_effect=fake_cap_anim), \
             patch.object(uia_capture, "try_read_uia_messages", side_effect=fake_uia_anim), \
             patch.object(uia_capture, "scroll_window_once"), \
             patch.object(uia_capture, "send_page_scroll_key"), \
             patch.object(uia_capture, "bring_window_to_front"), \
             patch.object(uia_capture.win32gui, "IsWindow", return_value=True), \
             patch.object(uia_capture.win32gui, "IsWindowVisible", return_value=True), \
             patch.object(uia_capture.time, "sleep"):
            res_anim = uia_capture.export_window_chat(12345, "Alice与Bob的聊天记录", output_dir=out_dir, combined_file=out_dir / "merged.txt")
        assert res_anim["stop_reason"] == "bottom" and res_anim["pages"] == 5

    frames = [Image.new("RGB", (540, 700), "white") for _ in range(95)]
    st_long = {"idx": 0, "stalls_left": 2}

    def fake_uia_long(hwnd):
        i = st_long["idx"]
        return [
            {"sender": "", "time": f"2026年1月15日 {10 + (i // 60):02d}:{i % 60:02d}", "texts": [f"msg_{i}"], "_rect": (0, 80, 540, 160)},
            {"sender": "", "time": f"2026年1月15日 {10 + ((i + 1) // 60):02d}:{(i + 1) % 60:02d}", "texts": [f"msg_{i + 1}"], "_rect": (0, 170, 540, 250)},
        ]

    def fake_scroll_long(hwnd, direction="down", notches=4, anchor_pos=None):
        if st_long["idx"] == 10 and st_long["stalls_left"] > 0:
            st_long["stalls_left"] -= 1
            return
        if st_long["idx"] < len(frames) - 1:
            st_long["idx"] += 1

    with tempfile.TemporaryDirectory(prefix="wx_exp_long_") as tmp:
        out_dir = Path(tmp)
        with patch.object(uia_capture, "capture_window_content_with_bbox", side_effect=lambda *a, **kw: (frames[st_long["idx"]], (0, 0, 540, 700))), \
             patch.object(uia_capture, "try_read_uia_messages", side_effect=fake_uia_long), \
             patch.object(uia_capture, "scroll_window_once", side_effect=fake_scroll_long), \
             patch.object(uia_capture, "send_page_scroll_key"), \
             patch.object(uia_capture, "bring_window_to_front"), \
             patch.object(uia_capture.win32gui, "IsWindow", return_value=True), \
             patch.object(uia_capture.time, "sleep"):
            res_long = uia_capture.export_window_chat(12345, "Alice与Bob的聊天记录", output_dir=out_dir, combined_file=out_dir / "merged.txt")
        assert res_long["stop_reason"] == "bottom" and res_long["pages"] == 95 and res_long["message_count"] == 96
    print("PASS: test_animated_sticker_and_long_chat_past_80_pages")


def test_window_closed_mid_capture_saves_partial_data() -> None:
    """Verify closing window mid-scroll saves captured messages instead of crashing on 1400."""
    blank = Image.new("RGB", (540, 700), "white")
    state = {"page": 0, "alive": True}

    def fake_uia(hwnd):
        p = state["page"]
        return [
            {"sender": "", "time": f"2026年1月15日 12:{p:02d}", "texts": [f"msg_{p}"], "_rect": (0, 80, 540, 160)},
            {"sender": "", "time": f"2026年1月15日 12:{p + 1:02d}", "texts": [f"msg_{p + 1}"], "_rect": (0, 170, 540, 250)},
        ]

    def fake_scroll(hwnd, direction="down", notches=4, anchor_pos=None):
        state["page"] += 1
        if state["page"] >= 3:
            state["alive"] = False
            raise RuntimeError("(1400, 'GetWindowRect', '无效的窗口句柄。')")

    with tempfile.TemporaryDirectory(prefix="wx_exp_close_") as tmp:
        out_dir = Path(tmp)
        comb = out_dir / "merged.txt"
        with patch.object(uia_capture, "capture_window_content_with_bbox", return_value=(blank, (0, 0, 540, 700))), \
             patch.object(uia_capture, "try_read_uia_messages", side_effect=fake_uia), \
             patch.object(uia_capture, "scroll_window_once", side_effect=fake_scroll), \
             patch.object(uia_capture, "bring_window_to_front"), \
             patch.object(uia_capture.win32gui, "IsWindow", side_effect=lambda h: state["alive"]), \
             patch.object(uia_capture.time, "sleep"):
            res = uia_capture.export_window_chat(12345, "Alice与Bob的聊天记录", output_dir=out_dir, combined_file=comb)
        assert res["stop_reason"] == "window_closed" and res["message_count"] >= 3
        assert Path(res["output_file"]).is_file() and comb.is_file() and "msg_0" in comb.read_text(encoding="utf-8")
    print("PASS: test_window_closed_mid_capture_saves_partial_data")


def test_batch_crawler_nested_cards_leaf_and_protection() -> None:
    """Verify card dedup, nested recursion, leaf F9 fallback, and main-window protection."""
    thumbs = [np.full((16, 32), float(i * 40), dtype=np.float32) for i in range(5)]
    cards = [{"name": "Bob: [聊天记录]", "thumb": t} for t in thumbs]
    assert batch_crawler.find_new_cards_start_index(cards[:3], cards[1:5]) == 2

    main_h, shell_h, leaf_h = 100, 200, 301
    open_wins = {main_h: "微信"}
    closed_hwnds = []
    blank = Image.new("RGB", (540, 700), "white")

    def fake_cards(hwnd, **kw):
        if hwnd == main_h:
            return [{"name": "Alice的聊天记录: [聊天记录]", "rect": (200, 200, 480, 280), "click_pts": [(300, 240)], "thumb": None}]
        if hwnd == shell_h:
            return [{"name": "Alice与Bob的聊天记录", "rect": (40, 120, 480, 190), "click_pts": [(200, 155)], "thumb": None}]
        return []

    def fake_click(parent_hwnd, card, before_hwnds, stop_flag=None):
        if parent_hwnd == main_h:
            open_wins[shell_h] = "Alice的聊天记录"
            return (shell_h, "Alice的聊天记录")
        open_wins[leaf_h] = "Alice与Bob的聊天记录"
        return (leaf_h, "Alice与Bob的聊天记录")

    def fake_uia(hwnd):
        if hwnd == shell_h:
            return [{"sender": "", "time": "", "texts": ["Alice: [聊天记录]"]}]
        return [{"sender": "Alice", "time": "2026年1月15日 09:00", "texts": ["早安"]}]

    def fake_close(hwnd, protected):
        if hwnd in protected or open_wins.get(hwnd) == "微信":
            return False
        closed_hwnds.append(hwnd)
        open_wins.pop(hwnd, None)
        return True

    with patch.object(batch_crawler, "list_visible_wechat_windows", side_effect=lambda: list(open_wins.items())), \
         patch.object(batch_crawler, "capture_window_content_with_bbox", return_value=(blank, (0, 0, 540, 700))), \
         patch.object(batch_crawler, "find_chat_record_cards_uia", side_effect=fake_cards), \
         patch.object(batch_crawler, "click_card_and_wait_popup", side_effect=fake_click), \
         patch.object(batch_crawler, "try_read_uia_messages", side_effect=fake_uia), \
         patch.object(batch_crawler, "close_popup_window", side_effect=fake_close), \
         patch.object(batch_crawler, "export_window_chat", return_value={"message_count": 5, "senders": ["Alice", "Bob"]}), \
         patch.object(batch_crawler, "bring_window_to_front"), \
         patch.object(batch_crawler, "scroll_window_once"), \
         patch.object(batch_crawler.win32gui, "IsWindow", return_value=True), \
         patch.object(batch_crawler.time, "sleep"):
        stats = batch_crawler.crawl_nested_chat_cards(main_h, "微信")
    assert stats["exported_segments"] == 1 and set(closed_hwnds) == {shell_h, leaf_h} and main_h in open_wins

    with patch.object(batch_crawler, "list_visible_wechat_windows", return_value=[(222, "Alice与Bob的聊天记录")]), \
         patch.object(batch_crawler, "capture_window_content_with_bbox", return_value=(blank, (0, 0, 540, 700))), \
         patch.object(batch_crawler, "find_chat_record_cards_uia", return_value=[]), \
         patch.object(batch_crawler, "try_read_uia_messages", return_value=fake_uia(leaf_h) * 2), \
         patch.object(batch_crawler, "export_window_chat", return_value={"message_count": 2, "senders": ["Alice"]}) as exp_mock, \
         patch.object(batch_crawler.win32gui, "IsWindow", return_value=True):
        leaf_stats = batch_crawler.crawl_nested_chat_cards(222, "Alice与Bob的聊天记录")
    assert leaf_stats["exported_segments"] == 1 and exp_mock.call_count == 1
    print("PASS: test_batch_crawler_nested_cards_leaf_and_protection")


def test_multi_format_export_and_cluster_cap() -> None:
    """Verify TXT/Markdown/JSON formatting, combined append, and cluster OCR cap <= 8."""
    msgs = [{"sender": "Alice", "time": "2026年1月15日 20:25", "texts": ["Hello"]}, {"sender": "Bob", "time": "2026年1月15日 20:26", "texts": ["World"]}]
    md_text, md_ext = format_messages(msgs, export_format="md", title="Alice与Bob的聊天记录")
    js_text, js_ext = format_messages(msgs, export_format="json", title="Alice与Bob的聊天记录")
    assert md_ext == "md" and "# Alice与Bob的聊天记录" in md_text and "**[2026年1月15日 20:25] Alice**: Hello" in md_text
    assert js_ext == "json" and json.loads(js_text)["message_count"] == 2

    tmp_dir = Path(tempfile.mkdtemp(prefix="wx_exp_fmt_"))
    try:
        comb = tmp_dir / "all.jsonl"
        append_to_combined_file(comb, "Seg1", msgs, export_format="json")
        assert json.loads(comb.read_text(encoding="utf-8").strip())["title"] == "Seg1"
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    res = SenderClusterResolver("Alice与Bob的聊天记录")
    with patch("wechat_exporter.sender_resolver.ocr_sender_patch", return_value="noise") as ocr_mock:
        for i in range(30):
            p = np.zeros((12, 40), dtype=bool)
            p[2:10, i % 20:(i % 20) + 5] = True
            p[1:3, (i * 3) % 30:((i * 3) % 30) + 6] = True
            res.register_patch(p)
    assert len(res.clusters) <= 8 and ocr_mock.call_count <= 8
    print("PASS: test_multi_format_export_and_cluster_cap")


def test_negative_cases_and_entrypoints() -> None:
    """Verify negative boundaries, main-window close refusal, CLI check-env, and GUI import."""
    try:
        extract_messages_from_image(ROOT_DIR / "missing_99999.png")
        raise AssertionError("Expected FileNotFoundError")
    except FileNotFoundError:
        pass
    assert extract_messages_from_image(Image.new("RGB", (400, 400), "white")) == []
    assert uia_capture.try_read_uia_messages(0) == []
    assert parse_title_participants("文件传输助手") is None
    assert extract_sender_patch_from_row(np.full((300, 550), 247.0, dtype=np.float32), (0, 2, 540, 80)) is None

    with patch.object(batch_crawler.win32gui, "IsWindow", return_value=True), \
         patch.object(batch_crawler.win32gui, "GetWindowText", return_value="微信"), \
         patch.object(batch_crawler.win32gui, "PostMessage") as post_mock:
        assert batch_crawler.close_popup_window(100, {100}) is False
        assert batch_crawler.close_popup_window(200, set()) is False
        post_mock.assert_not_called()

    gui_mod = importlib.import_module("wechat_exporter.gui")
    assert hasattr(gui_mod, "WeChatExporterApp")
    assert cli.main(["--version"]) == 0
    assert (ROOT_DIR / "run.bat").read_text(encoding="utf-8").count("wechat_exporter") >= 1
    print("PASS: test_negative_cases_and_entrypoints")


if __name__ == "__main__":
    test_synthetic_screenshot_and_uia_sender_binding()
    test_kaomoji_and_no_speaker3_leak()
    test_merge_dedup_and_boundary_sender_tolerance()
    test_frames_are_same_and_duplicate_preservation()
    test_animated_sticker_and_long_chat_past_80_pages()
    test_window_closed_mid_capture_saves_partial_data()
    test_batch_crawler_nested_cards_leaf_and_protection()
    test_multi_format_export_and_cluster_cap()
    test_negative_cases_and_entrypoints()
    print("\nALL_TESTS_PASSED")
