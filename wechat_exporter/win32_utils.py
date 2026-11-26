"""Low-level Win32 window inspection, capture, hotkey, and scroll helpers."""
import ctypes
from pathlib import Path
import time
import win32api
import win32con
import win32gui
import win32process
from PIL import Image, ImageGrab


def enable_dpi_awareness() -> None:
    """Enable per-monitor DPI awareness so Win32 coordinates match physical pixels."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def get_process_name(pid: int) -> str:
    """Return executable filename for a PID using Win32 API."""
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = ctypes.c_uint(512)
        ok = ctypes.windll.kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
        return Path(buf.value).name if ok and buf.value else ""
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def get_window_under_cursor() -> tuple[int, str, str, tuple[int, int]]:
    """Return (root_hwnd, title, process_name, (mx, my)) under the current mouse cursor."""
    mx, my = win32api.GetCursorPos()
    pt_hwnd = win32gui.WindowFromPoint((mx, my))
    if not pt_hwnd:
        return (0, "", "", (mx, my))
    root = win32gui.GetAncestor(pt_hwnd, win32con.GA_ROOT) or pt_hwnd
    title = (win32gui.GetWindowText(root) or "").strip()
    _, pid = win32process.GetWindowThreadProcessId(root)
    return (root, title, get_process_name(pid), (mx, my))


def is_f8_pressed() -> bool:
    """Return True while F8 is held down."""
    return bool(win32api.GetAsyncKeyState(win32con.VK_F8) & 0x8000)


def is_f9_pressed() -> bool:
    """Return True while F9 is held down."""
    return bool(win32api.GetAsyncKeyState(win32con.VK_F9) & 0x8000)


def is_escape_pressed() -> bool:
    """Return True while ESC is held down."""
    return bool(win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8000)


def bring_window_to_front(hwnd: int) -> None:
    """Reliably restore and raise the target window above other windows."""
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW
    try:
        win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)
        win32gui.SetWindowPos(hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0, flags)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass


def capture_window_content_with_bbox(hwnd: int, crop_top: int = 58, crop_right: int = 16, ensure_front: bool = True) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """Capture target window content area and return (PIL Image, screen bbox)."""
    if ensure_front or win32gui.GetForegroundWindow() != hwnd:
        bring_window_to_front(hwnd)
        time.sleep(0.15)
    else:
        time.sleep(0.05)
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    bbox = (l + 4, min(b - 20, t + crop_top), max(l + 40, r - crop_right), b - 6)
    return ImageGrab.grab(bbox=bbox, all_screens=True), bbox


def capture_window_content(hwnd: int, crop_top: int = 58, crop_right: int = 16) -> Image.Image:
    """Bring target window to front and grab its content area."""
    img, _ = capture_window_content_with_bbox(hwnd, crop_top=crop_top, crop_right=crop_right, ensure_front=True)
    return img


def get_safe_scroll_point(hwnd: int, anchor_pos: tuple[int, int] | None = None) -> tuple[int, int]:
    """Return a safe cursor coordinate strictly inside the scrollable chat area."""
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    sl, st, sr, sb = l + 60, t + 90, max(l + 70, r - 40), max(t + 100, b - 40)
    if anchor_pos and sl <= anchor_pos[0] <= sr and st <= anchor_pos[1] <= sb:
        return anchor_pos
    return ((l + r) // 2, t + int((b - t) * 0.55))


def scroll_window_once(hwnd: int, direction: str = "down", notches: int = 4, anchor_pos: tuple[int, int] | None = None) -> None:
    """Scroll wheel at a safe point inside the window."""
    cx, cy = get_safe_scroll_point(hwnd, anchor_pos)
    win32api.SetCursorPos((cx, cy))
    delta = -120 * notches if direction == "down" else 120 * notches
    win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, delta, 0)


def send_page_scroll_key(hwnd: int, direction: str = "down") -> None:
    """Send PageDown/PageUp as a fallback scroll trigger when wheel events stall."""
    bring_window_to_front(hwnd)
    cx, cy = get_safe_scroll_point(hwnd, None)
    win32api.SetCursorPos((cx, cy))
    vk = win32con.VK_NEXT if direction == "down" else win32con.VK_PRIOR
    win32api.keybd_event(vk, 0, 0, 0)
    time.sleep(0.03)
    win32api.keybd_event(vk, 0, win32con.KEYEVENTF_KEYUP, 0)
