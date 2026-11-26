"""Visual sender patch extraction, clustering, and participant resolution."""
from difflib import SequenceMatcher
import re
import unicodedata
import numpy as np
from PIL import Image

_TITLE_RE = re.compile(r"^(.+?)与(.+?)的聊天记录$")
_UIA_TIME_RE = re.compile(
    r"^(.*?)\s+((?:\d{4}年)?\d{1,2}月\d{1,2}日\s+\d{1,2}:\d{2}|(?:昨天|前天|星期[一二三四五六日天])\s+\d{1,2}:\d{2}|\d{1,2}:\d{2})$",
    re.DOTALL,
)


def parse_title_participants(title: str) -> tuple[str, str] | None:
    """Parse both participant names from a merged WeChat chat-history window title."""
    m = _TITLE_RE.match((title or "").strip())
    if not m:
        return None
    p1, p2 = m.group(1).strip(), m.group(2).strip()
    return (p1, p2) if p1 and p2 else None


def split_uia_text_and_time(raw_text: str) -> tuple[str, str]:
    """Split trailing WeChat timestamp from a UIA row string."""
    s = (raw_text or "").strip()
    m = _UIA_TIME_RE.match(s)
    if not m:
        return (s, "")
    return (m.group(1).strip(), m.group(2).strip())


def _fg_mask(arr: np.ndarray, bg_lum: float, delta: float = 18.0) -> np.ndarray:
    if bg_lum > 128.0:
        return arr < min(232.0, bg_lum - delta)
    return arr > max(24.0, bg_lum + delta)


def _find_avatar_right_edge(gray: np.ndarray, hy1: int, hy2: int, row_l: int, row_r: int, bg_lum: float) -> int:
    """Detect avatar block on the left of a header row and return safe sender x_start."""
    h, _ = gray.shape[:2]
    y2 = min(h, hy2 + 16)
    x2 = min(row_r, row_l + 130)
    if y2 <= hy1 or x2 <= row_l + 24:
        return row_l + 12
    sub = gray[hy1:y2, row_l:x2]
    fg = _fg_mask(sub, bg_lum, delta=20.0)
    col_active = fg.sum(axis=0) >= max(4, int((y2 - hy1) * 0.25))
    run_start = None
    for idx, active in enumerate(col_active):
        if active and run_start is None:
            run_start = idx
        elif not active and run_start is not None:
            if idx - run_start >= 20 and run_start <= 45:
                return row_l + idx + 3
            run_start = None
    if run_start is not None and len(col_active) - run_start >= 20 and run_start <= 45:
        return row_l + len(col_active) + 3
    return row_l + 12


def extract_sender_patch_at_header_y(
    img_gray: np.ndarray,
    hy1: int,
    hy2: int,
    ts_x1: int,
    row_l: int = 0,
    row_r: int | None = None,
) -> np.ndarray | None:
    """Crop and binarize the sender name patch given header y-bounds and timestamp x_start."""
    h, w = img_gray.shape[:2]
    rl = max(0, int(row_l))
    rr = w if row_r is None else min(w, int(row_r))
    y1, y2 = max(0, int(hy1)), min(h, int(hy2))
    if y2 <= y1 or rr <= rl or ts_x1 <= rl + 15:
        return None
    bg_lum = float(np.median(img_gray[y1:y2, rl:rr]))
    sx1 = _find_avatar_right_edge(img_gray, y1, y2, rl, rr, bg_lum)
    sx2 = min(rr, int(ts_x1) - 4)
    if sx2 - sx1 < 4:
        return None
    mask = _fg_mask(img_gray[y1:y2, sx1:sx2], bg_lum, delta=18.0)
    if int(mask.sum()) < 4:
        return None
    ys = np.where(mask.any(axis=1))[0]
    xs = np.where(mask.any(axis=0))[0]
    patch = mask[ys[0]:ys[-1] + 1, xs[0]:xs[-1] + 1]
    ph, pw = patch.shape
    if not (4 <= ph <= 26 and 4 <= pw <= 280):
        return None
    return patch


def extract_sender_patch_from_row(img_gray: np.ndarray, row_rect: tuple[int, int, int, int]) -> np.ndarray | None:
    """Locate the timestamp-anchored header line in a UIA row and return its sender patch."""
    rx1, ry1, rx2, ry2 = [int(v) for v in row_rect]
    h, w = img_gray.shape[:2]
    if ry1 < 4 or ry1 + 16 > h or (rx2 - rx1) < 120:
        return None
    rl, rr = max(0, rx1), min(w, rx2)
    top_y, bot_y = max(0, ry1), min(h, ry2, max(0, ry1) + 52)
    if bot_y - top_y < 8 or rr - rl < 120:
        return None
    bg_lum = float(np.median(img_gray[top_y:bot_y, rl:rr]))
    mid_l = rl + int((rr - rl) * 0.10)
    mid_r = max(mid_l + 1, rr - int((rr - rl) * 0.08))
    divider = _fg_mask(img_gray[top_y:bot_y, mid_l:mid_r], bg_lum, delta=12.0).mean(axis=1) >= 0.65
    ts_x1 = max(rl + int((rr - rl) * 0.55), rr - 240)
    ts_x2 = max(ts_x1 + 1, rr - 6)
    ts_fg = _fg_mask(img_gray[top_y:bot_y, ts_x1:ts_x2], bg_lum, delta=18.0)
    ts_rows = ts_fg.any(axis=1) & (~divider)
    runs, start = [], None
    for idx, val in enumerate(ts_rows):
        if val and start is None:
            start = idx
        elif not val and start is not None:
            runs.append((start, idx - 1))
            start = None
    if start is not None:
        runs.append((start, len(ts_rows) - 1))
    hdr_run = next(((s, e) for s, e in runs if 5 <= (e - s + 1) <= 26), None)
    if hdr_run is None:
        return None
    s, e = hdr_run
    hy1, hy2 = top_y + s - 2, top_y + e + 3
    if hy1 <= 4:
        return None
    ts_cols = np.where(ts_fg[s:e + 1].any(axis=0))[0]
    actual_ts_x1 = ts_x1 + int(ts_cols[0]) if len(ts_cols) else ts_x1
    return extract_sender_patch_at_header_y(img_gray, hy1, hy2, actual_ts_x1, row_l=rl, row_r=rr)


def patch_iou(a: np.ndarray, b: np.ndarray) -> float:
    """Compute max IoU between two binary patches allowing +/-1px subpixel shift."""
    ha, wa = a.shape
    hb, wb = b.shape
    if abs(ha - hb) > 3 or abs(wa - wb) > 4:
        return 0.0
    ch, cw = max(ha, hb) + 2, max(wa, wb) + 2
    ca = np.zeros((ch, cw), dtype=bool)
    ca[1:1 + ha, 1:1 + wa] = a
    best = 0.0
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            cb = np.zeros((ch, cw), dtype=bool)
            y0, x0 = 1 + dy, 1 + dx
            if y0 < 0 or x0 < 0 or y0 + hb > ch or x0 + wb > cw:
                continue
            cb[y0:y0 + hb, x0:x0 + wb] = b
            union = int((ca | cb).sum())
            if union > 0:
                iou = float((ca & cb).sum()) / union
                if iou > best:
                    best = iou
    return best


def ocr_sender_patch(patch: np.ndarray) -> str:
    """Upscale a binary sender patch with generous white padding and run RapidOCR."""
    if patch is None or patch.size == 0:
        return ""
    from .ocr_parser import _normalize_ocr_raw, get_ocr_engine
    arr = np.where(patch, 0, 255).astype(np.uint8)
    pil = Image.fromarray(arr, mode="L").convert("RGB")
    up = pil.resize((pil.width * 3, pil.height * 3), Image.Resampling.NEAREST)
    canvas = Image.new("RGB", (up.width + 48, up.height + 48), (255, 255, 255))
    canvas.paste(up, (24, 24))
    raw = get_ocr_engine()(np.asarray(canvas))
    raw_res = raw[0] if isinstance(raw, tuple) else raw
    boxes = _normalize_ocr_raw(raw_res, 1.0)
    return "".join(b["text"] for b in boxes).strip()


def _is_regular_text(name: str) -> bool:
    for ch in name:
        if ch.isspace():
            continue
        cat = unicodedata.category(ch)
        if not (cat.startswith("L") or cat.startswith("N")):
            return False
    return bool(name.strip())


def _visual_width_units(name: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in name)


def _name_similarity(ocr_txt: str, participant: str) -> float:
    o = re.sub(r"\s+", "", ocr_txt or "").lower()
    p = re.sub(r"\s+", "", participant or "").lower()
    if not o or not p:
        return 0.0
    if o == p:
        return 1.0
    if len(p) == 1:
        return 1.0 if p in o and len(o) <= 2 else 0.0
    return SequenceMatcher(None, o, p).ratio()


class SenderClusterResolver:
    """Cluster visually identical sender patches and resolve them to chat participants."""

    def __init__(self, title: str = ""):
        self.title = (title or "").strip()
        self.participants = parse_title_participants(self.title)
        self.clusters: list[dict] = []
        self.max_clusters = 8 if self.participants else 25

    def register_patch(self, patch: np.ndarray | None) -> int | None:
        if patch is None or int(patch.sum()) < 4:
            return None
        best_id, best_iou = None, 0.0
        for cid, cl in enumerate(self.clusters):
            score = patch_iou(patch, cl["patch"])
            if score >= 0.65 and score > best_iou:
                best_id, best_iou = cid, score
        if best_id is not None:
            self.clusters[best_id]["count"] += 1
            return best_id
        if len(self.clusters) >= self.max_clusters:
            fb_id, fb_iou = None, 0.0
            for cid, cl in enumerate(self.clusters):
                score = patch_iou(patch, cl["patch"])
                if score >= 0.40 and score > fb_iou:
                    fb_id, fb_iou = cid, score
            if fb_id is not None:
                self.clusters[fb_id]["count"] += 1
            return fb_id
        ocr_txt = ocr_sender_patch(patch)
        self.clusters.append({"patch": patch, "ocr": ocr_txt, "count": 1})
        return len(self.clusters) - 1

    def resolve_all_labels(self) -> dict[int, str]:
        if not self.clusters:
            return {}
        if self.participants is None:
            return {i: (cl["ocr"] or f"发言人{i + 1}") for i, cl in enumerate(self.clusters)}
        p1, p2 = self.participants
        labels: dict[int, str] = {}
        matched_p: set[str] = set()
        for cid, cl in enumerate(self.clusters):
            s1, s2 = _name_similarity(cl["ocr"], p1), _name_similarity(cl["ocr"], p2)
            if s1 >= 0.75 and s1 > s2 and p1 not in matched_p:
                labels[cid] = p1
                matched_p.add(p1)
            elif s2 >= 0.75 and s2 > s1 and p2 not in matched_p:
                labels[cid] = p2
                matched_p.add(p2)
        unmatched_cids = [i for i in range(len(self.clusters)) if i not in labels]
        remaining_p = [p for p in (p1, p2) if p not in matched_p]
        if len(matched_p) == 1 and len(remaining_p) == 1:
            for cid in unmatched_cids:
                labels[cid] = remaining_p[0]
        elif not matched_p:
            if len(self.clusters) == 1:
                r1, r2 = _is_regular_text(p1), _is_regular_text(p2)
                labels[0] = (p2 if r1 else p1) if r1 != r2 else (self.clusters[0]["ocr"] or p1)
            elif len(self.clusters) == 2:
                w0, w1 = self.clusters[0]["patch"].shape[1], self.clusters[1]["patch"].shape[1]
                u1, u2 = _visual_width_units(p1), _visual_width_units(p2)
                labels[0], labels[1] = (p1, p2) if ((w0 <= w1 and u1 <= u2) or (w0 > w1 and u1 > u2)) else (p2, p1)
        primary_cids = list(labels.keys())
        for cid in range(len(self.clusters)):
            if cid in labels:
                continue
            best_cid, best_iou = None, 0.0
            for pcid in primary_cids:
                score = patch_iou(self.clusters[cid]["patch"], self.clusters[pcid]["patch"])
                if score >= 0.45 and score > best_iou:
                    best_cid, best_iou = pcid, score
            labels[cid] = labels[best_cid] if best_cid is not None else ""
        return labels


def infer_normal_chat_sender(img: Image.Image, row_rect: tuple[int, int, int, int], title: str) -> str:
    """Infer sender ('我' vs peer title) for a standard 1-on-1 chat bubble row."""
    rx1, ry1, rx2, ry2 = [int(v) for v in row_rect]
    arr = np.asarray(img.convert("RGB"))
    h, w, _ = arr.shape
    x1, y1, x2, y2 = max(0, rx1), max(0, ry1), min(w, rx2), min(h, ry2)
    if x2 <= x1 or y2 <= y1:
        return title or "对方"
    crop = arr[y1:y2, x1:x2].astype(np.int16)
    r, g, b = crop[:, :, 0], crop[:, :, 1], crop[:, :, 2]
    if float(((g > r + 20) & (g > b + 20) & (g > 140)).mean()) >= 0.015:
        return "我"
    bg_lum = float(np.median(crop.mean(axis=2)))
    xs = np.where(np.abs(crop.mean(axis=2) - bg_lum) > 20.0)[1]
    if len(xs) > 20 and float(xs.mean()) > (x2 - x1) * 0.56:
        return "我"
    return (title or "").strip() or "对方"
