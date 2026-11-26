"""CLI entrypoint for WeChat Chat Exporter."""
import argparse
import importlib
import sys
from . import __version__

_REQUIRED_DEPS = [
    ("numpy", "数值与图像处理"),
    ("PIL", "Pillow 截图与图像缩放"),
    ("win32gui", "pywin32 Windows 窗口控制"),
    ("uiautomation", "Windows UI Automation 控件读取"),
    ("rapidocr_onnxruntime", "RapidOCR 本地离线识别"),
]


def check_environment() -> tuple[bool, list[tuple[str, str, bool]]]:
    """Verify required Python dependencies can be imported."""
    results = []
    all_ok = True
    for mod_name, desc in _REQUIRED_DEPS:
        try:
            importlib.import_module(mod_name)
            results.append((mod_name, desc, True))
        except Exception:
            results.append((mod_name, desc, False))
            all_ok = False
    return all_ok, results


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, verify environment, or launch the Tkinter GUI."""
    parser = argparse.ArgumentParser(prog="wechat-exporter", description="Windows WeChat 4.x 离线聊天记录导出工具")
    parser.add_argument("--version", action="store_true", help="显示版本号并退出")
    parser.add_argument("--check-env", action="store_true", help="检查本地依赖环境并退出")
    args = parser.parse_args(argv)
    if args.version:
        print(f"wechat-chat-exporter {__version__}")
        return 0
    if args.check_env:
        ok, rows = check_environment()
        print(f"Python: {sys.version.split()[0]}")
        for mod, desc, status in rows:
            mark = "OK" if status else "MISSING"
            print(f"  [{mark}] {mod:<22} ({desc})")
        return 0 if ok else 1
    from .gui import main as gui_main
    gui_main()
    return 0
