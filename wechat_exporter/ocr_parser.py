

"""Offline OCR and chat-layout parser for WeChat 4.x windows."""
from difflib import SequenceMatcher
from pathlib import Path
import re
import numpy as np
from PIL import Image
from .formatters import format_messages_text

_OCR_ENGINE = None
_TIME_RE = re.compile(
    r"^(?:(?:\d{4}年)?\d{1,2}月\d{1,2}日|(?:昨天|前天|星期[一二三四五六日天]))?\d{1,2}[:：]\d{2}$"
)
_UI_NOISE_RE = re.compile(r"^[·.\-_=+|\\/*×✕□—…]+$")


def get_ocr_engine():
    """Return a lazily initialized singleton RapidOCR engine."""
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError:
            from rapidocr import RapidOCR
        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def _load_image(img_or_path) -> Image.Image:
    if isinstance(img_or_path, (str, Path)):
        path = Path(img_or_path)
        if not path.is_file():
            raise FileNotFoundError(f"Image file not found: {path}")
        with Image.open(path) as im:
            im = im.convert("RGB")
            im.load()
    elif isinstance(img_or_path, Image.Image):
        im = img_or_path.convert("RGB")
    else:
        raise TypeError(f"Unsupported image input: {type(img_or_path).__name__}")
    if im.width <= 0 or im.height <= 0:
        raise ValueError("Image has zero width or height")
    return im


def preprocess_for_ocr(img: Image.Image) -> tuple[np.ndarray, float]:
    """Upscale small screenshots and gently darken light-gray WeChat metadata text."""
    scale = 2.0 if img.width < 900 else 1.0
    if scale != 1.0:
        img = img.resize((int(img.width * scale), int(img.height * scale)), Image.Resampling.LANCZOS)
    arr = np.asarray(img, dtype=np.float32)
    gray = arr.mean(axis=2, keepdims=True)
    mask = (gray >= 100.0) & (gray <= 235.0)
    darkened = ((arr / 255.0) ** 2.6) * 255.0
    arr = np.where(mask, darkened, arr)
    return np.clip(arr, 0, 255).astype(np.uint8), scale


def _normalize_ocr_raw(raw_result, scale: float) -> list[dict]:
    items = []
    if hasattr(raw_result, "boxes") and hasattr(raw_result, "txts"):
        boxes_seq = raw_result.boxes or []
        txts_seq = raw_result.txts or []
        scores_seq = raw_result.scores or [1.0] * len(txts_seq)
        pairs = zip(boxes_seq, txts_seq, scores_seq)
    elif isinstance(raw_result, list):
        pairs = raw_result
    else:
        return items
    for entry in pairs:
        if len(entry) < 2:
            continue
        pts, text = entry[0], str(entry[1]).strip()
        score = float(entry[2]) if len(entry) > 2 and entry[2] is not None else 1.0
        if not text:
            continue
        xs = [float(p[0]) / scale for p in pts]
        ys = [float(p[1]) / scale for p in pts]
        x1, x2, y1, y2 = min(xs), max(xs), min(ys), max(ys)
        items.append({"text": text, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "yc": (y1 + y2) / 2.0, "h": max(1.0, y2 - y1), "score": score})
    items.sort(key=lambda b: (round(b["yc"] / 6.0), b["x1"]))
    return items


def run_ocr(img_or_path) -> list[dict]:
    """Run RapidOCR on an image or path and return normalized bounding boxes."""
    img = _load_image(img_or_path)
    arr, scale = preprocess_for_ocr(img)
    engine = get_ocr_engine()
    raw = engine(arr)
    raw_result = raw[0] if isinstance(raw, tuple) else raw
    return _normalize_ocr_raw(raw_result, scale)


def _is_timestamp_box(box: dict, img_w: int) -> bool:
    if box["x1"] < img_w * 0.42:
        return False
    compact = re.sub(r"\s+", "", box["text"])
    return bool(_TIME_RE.match(compact))


def parse_chat_boxes(boxes: list[dict], img_w: int, img_h: int, img_gray: np.ndarray | None = None, title: str = "", resolver=None) -> list[dict]:
    """Structure OCR boxes into chat message dicts with sender, time, and texts."""
    if not title:
        top_titles = [b["text"].strip() for b in boxes if b["y1"] < 95 and "的聊天记录" in b["text"]]
        if top_titles:
            title = top_titles[0]
    filtered = [
        b for b in boxes
        if not (
            (b["y1"] < 95 and b["x1"] < img_w * 0.25 and "聊天记录" in b["text"])
            or b["x2"] < img_w * 0.11
            or _UI_NOISE_RE.match(b["text"])
        )
    ]
    time_boxes = [b for b in filtered if _is_timestamp_box(b, img_w)]
    if not time_boxes:
        return [{"sender": "", "time": "", "texts": [b["text"]]} for b in filtered]
    used_ids = {id(b) for b in time_boxes}
    headers = []
    from .sender_resolver import SenderClusterResolver, extract_sender_patch_at_header_y
    local_res = resolver if resolver is not None else (SenderClusterResolver(title) if img_gray is not None else None)
    for tb in time_boxes:
        tol = max(14.0, tb["h"] * 1.1)
        left_cands = [b for b in filtered if id(b) not in used_ids and b["x2"] <= tb["x1"] and abs(b["yc"] - tb["yc"]) <= tol]
        sender = " ".join(b["text"] for b in sorted(left_cands, key=lambda x: x["x1"])).strip()
        for b in left_cands:
            used_ids.add(id(b))
        cid = None
        if local_res is not None and img_gray is not None:
            patch = extract_sender_patch_at_header_y(img_gray, int(tb["y1"]) - 3, int(tb["y2"]) + 3, int(tb["x1"]))
            if patch is not None:
                cid = local_res.register_patch(patch)
        headers.append({"yc": tb["yc"], "sender": sender, "time": tb["text"].replace("：", ":").strip(), "texts": [], "cid": cid})
    if local_res is not None and resolver is None:
        label_map = local_res.resolve_all_labels()
        for h in headers:
            if not h["sender"] and h["cid"] is not None:
                h["sender"] = label_map.get(h["cid"], "")
    headers.sort(key=lambda h: h["yc"])
    body_boxes = sorted([b for b in filtered if id(b) not in used_ids], key=lambda b: (b["yc"], b["x1"]))
    orphan_texts = []
    for b in body_boxes:
        prior = [h for h in headers if h["yc"] <= b["yc"] + 4.0]
        if prior:
            prior[-1]["texts"].append(b["text"])
        else:
            orphan_texts.append(b["text"])
    messages = [{"sender": "", "time": "", "texts": orphan_texts}] if orphan_texts else []
    for h in headers:
        texts = h["texts"] if h["texts"] else ["[图片/表情]"]
        msg = {"sender": h["sender"], "time": h["time"], "texts": texts}
        if resolver is not None and h["cid"] is not None:
            msg["_cluster_id"] = h["cid"]
        messages.append(msg)
    return messages


def extract_messages_from_image(img_or_path, title: str = "", resolver=None) -> list[dict]:
    """Extract structured chat messages from a screenshot path or PIL Image."""
    img = _load_image(img_or_path)
    boxes = run_ocr(img)
    img_gray = np.asarray(img.convert("L"), dtype=np.float32)
    return parse_chat_boxes(boxes, img.width, img.height, img_gray=img_gray, title=title, resolver=resolver)


def frames_are_same(img1: Image.Image, img2: Image.Image, threshold: float = 0.8) -> bool:
    """Return True when two screenshots have nearly identical pixel content."""
    a = np.asarray(img1.convert("L").resize((320, 320), Image.Resampling.BILINEAR), dtype=np.float32)
    b = np.asarray(img2.convert("L").resize((320, 320), Image.Resampling.BILINEAR), dtype=np.float32)
    diff = np.abs(a - b)
    return float(np.mean(diff)) < threshold and float((diff > 15.0).mean()) < 0.0008


def _norm_body(msg: dict) -> str:
    return re.sub(r"[\s\W_]+", "", "\n".join(msg.get("texts", [])))


def _norm_time(ts: str) -> str:
    return re.sub(r"\s+", "", ts or "").replace("：", ":")


def _msgs_match(a: dict, b: dict, allow_sender_mismatch: bool = False) -> bool:
    ta, tb = _norm_time(a.get("time", "")), _norm_time(b.get("time", ""))
    if ta != tb:
        return False
    if not allow_sender_mismatch:
        sa, sb = a.get("sender", "").strip(), b.get("sender", "").strip()
        if sa and sb and sa != sb:
            return False
    ba, bb = _norm_body(a), _norm_body(b)
    if ba == bb:
        return True
    if not ba or not bb:
        return False
    return SequenceMatcher(None, ba, bb).ratio() >= 0.85


def _merge_two_msgs(old_m: dict, new_m: dict) -> dict:
    merged = dict(old_m)
    if not merged.get("sender", "").strip() and new_m.get("sender", "").strip():
        merged["sender"] = new_m["sender"].strip()
    if merged.get("_cluster_id") is None and new_m.get("_cluster_id") is not None:
        merged["_cluster_id"] = new_m["_cluster_id"]
    return merged


def _tail_can_be_replaced(tail_msg: dict, next_msg: dict) -> bool:
    tt, nt = _norm_time(tail_msg.get("time", "")), _norm_time(next_msg.get("time", ""))
    if tt and nt and tt == nt:
        return True
    if not tt and _norm_body(tail_msg) in _norm_body(next_msg):
        return True
    return False


def merge_messages_dedup(existing: list[dict], incoming: list[dict]) -> list[dict]:
    """Append incoming messages while removing overlaps and backfilling clipped senders."""
    if not existing:
        return [dict(m) for m in incoming]
    if not incoming:
        return [dict(m) for m in existing]
    best = None
    head_opts = (0, 1) if len(incoming) > 1 and not incoming[0].get("time", "").strip() and not incoming[0].get("sender", "").strip() else (0,)
    tail_opts = (0, 1) if len(existing) > 1 else (0,)
    for drop_tail in tail_opts:
        ex_view = existing[:-1] if drop_tail else existing
        for drop_head in head_opts:
            in_view = incoming[drop_head:]
            max_k = min(60, len(ex_view), len(in_view))
            for k in range(max_k, 0, -1):
                if all(_msgs_match(ex_view[-k + i], in_view[i], allow_sender_mismatch=(k >= 2 and i == 0)) for i in range(k)):
                    if drop_tail == 1 and not (k < len(in_view) and _tail_can_be_replaced(existing[-1], in_view[k])):
                        continue
                    cand = ((k, -drop_tail, -drop_head), drop_tail, drop_head, k)
                    if best is None or cand[0] > best[0]:
                        best = cand
                    break
    if best is None:
        return [dict(m) for m in existing] + [dict(m) for m in incoming]
    _, drop_tail, drop_head, k = best
    in_view = incoming[drop_head:]
    kept = [dict(m) for m in (existing[:-1] if drop_tail else existing)]
    for i in range(k):
        kept[-k + i] = _merge_two_msgs(kept[-k + i], in_view[i])
    tail_add = [dict(m) for m in in_view[k:]]
    if drop_tail == 1 and tail_add:
        tail_add[0] = _merge_two_msgs(tail_add[0], existing[-1])
    return kept + tail_add
