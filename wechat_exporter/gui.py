"""Modern light-card Tkinter GUI for WeChat 4.x offline chat exporter."""
import ctypes
from datetime import datetime
import os
from pathlib import Path
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText
import traceback
import winsound
import win32con
import win32gui
from . import __version__
from .batch_crawler import crawl_nested_chat_cards, scan_open_chat_record_windows
from .uia_capture import DEFAULT_EXPORT_DIR, enable_dpi_awareness, export_window_chat, get_window_under_cursor, is_f8_pressed, is_f9_pressed

_SINGLETON_MUTEX = None
_COLORS = {
    "bg": "#F6F7F9",
    "card": "#FFFFFF",
    "border": "#E2E8F0",
    "accent": "#07C160",
    "accent_bg": "#E7F9EF",
    "text": "#1E293B",
    "muted": "#64748B",
    "warn": "#D97706",
    "term_bg": "#0F172A",
    "term_fg": "#E2E8F0",
}


class WeChatExporterApp:
    """Always-on-top modern card GUI: F8 single window, F9 nested batch crawl."""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"WeChat Chat Exporter v{__version__}")
        self.root.geometry("540x520")
        self.root.configure(bg=_COLORS["bg"])
        self.root.attributes("-topmost", True)
        self.stop_event = threading.Event()
        self.is_exporting = False
        self._prev_f8 = False
        self._prev_f9 = False
        self.segment_count = 0
        self.total_count = 0
        self.export_dir = DEFAULT_EXPORT_DIR
        self._setup_styles()
        self._build_ui()
        self.root.update_idletasks()
        self.self_hwnd = win32gui.GetAncestor(self.root.winfo_id(), win32con.GA_ROOT) or self.root.winfo_id()
        self.root.after(200, self._poll_cursor_and_hotkey)

    def _setup_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TFrame", background=_COLORS["bg"])
        style.configure("Card.TFrame", background=_COLORS["card"])
        style.configure("TRadiobutton", background=_COLORS["card"], foreground=_COLORS["text"], font=("Microsoft YaHei UI", 9))
        style.configure("TButton", font=("Microsoft YaHei UI", 9), padding=(8, 4))

    def _build_ui(self) -> None:
        top = tk.Frame(self.root, bg=_COLORS["bg"])
        top.pack(fill="x", padx=14, pady=(12, 6))
        tk.Label(top, text="微信聊天记录离线导出器", bg=_COLORS["bg"], fg=_COLORS["text"], font=("Microsoft YaHei UI", 12, "bold")).pack(side="left")
        self.badge_var = tk.StringVar(value="● 待命")
        self.badge = tk.Label(top, textvariable=self.badge_var, bg="#E2E8F0", fg=_COLORS["muted"], padx=8, pady=2, font=("Microsoft YaHei UI", 8, "bold"))
        self.badge.pack(side="right")

        self.aim_var = tk.StringVar(value="将鼠标移至微信窗口：F8 抓当前窗 | F9 递归连抓卡片")
        self.aim_lbl = tk.Label(self.root, textvariable=self.aim_var, bg=_COLORS["bg"], fg=_COLORS["muted"], anchor="w", font=("Microsoft YaHei UI", 9))
        self.aim_lbl.pack(fill="x", padx=14, pady=(0, 6))

        card = tk.Frame(self.root, bg=_COLORS["card"], highlightbackground=_COLORS["border"], highlightthickness=1)
        card.pack(fill="x", padx=14, pady=4)
        self._build_settings_card(card)

        btn_bar = tk.Frame(self.root, bg=_COLORS["bg"])
        btn_bar.pack(fill="x", padx=14, pady=(8, 4))
        ttk.Button(btn_bar, text="扫已开子窗", command=self._start_scan_open_windows).pack(side="left", padx=(0, 6))
        ttk.Button(btn_bar, text="打开导出目录", command=self.open_export_dir).pack(side="left", padx=(0, 6))
        ttk.Button(btn_bar, text="清空汇总", command=self.clear_combined).pack(side="left", padx=(0, 6))
        self.btn_stop = ttk.Button(btn_bar, text="停止 (ESC)", command=self.stop_export, state="disabled")
        self.btn_stop.pack(side="right")

        self.stat_var = tk.StringVar(value="已导出 0 段 · 0 条消息  |  F8 单窗 · F9 全自动连抓")
        tk.Label(self.root, textvariable=self.stat_var, bg=_COLORS["bg"], fg=_COLORS["muted"], anchor="w", font=("Microsoft YaHei UI", 8)).pack(fill="x", padx=14, pady=(2, 4))

        self.log_box = ScrolledText(self.root, height=12, bg=_COLORS["term_bg"], fg=_COLORS["term_fg"], insertbackground="#FFFFFF", relief="flat", font=("Consolas", 9), padx=8, pady=6)
        self.log_box.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        for tag, color in (("ok", "#4ADE80"), ("warn", "#FBBF24"), ("err", "#F87171"), ("info", "#60A5FA")):
            self.log_box.tag_config(tag, foreground=color)
        self.log("就绪：单窗拉到顶按 F8；含【聊天记录】卡片列表按 F9 自动连抓。")

    def _build_settings_card(self, card: tk.Frame) -> None:
        pad = {"padx": 10, "pady": 4}
        r1 = ttk.Frame(card, style="Card.TFrame")
        r1.pack(fill="x", **pad)
        tk.Label(r1, text="方向:", bg=_COLORS["card"], fg=_COLORS["muted"], width=6, anchor="w", font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.dir_var = tk.StringVar(value="down")
        ttk.Radiobutton(r1, text="合并转发 (向下)", variable=self.dir_var, value="down").pack(side="left", padx=4)
        ttk.Radiobutton(r1, text="普通聊天 (向上)", variable=self.dir_var, value="up").pack(side="left", padx=4)

        r2 = ttk.Frame(card, style="Card.TFrame")
        r2.pack(fill="x", **pad)
        tk.Label(r2, text="引擎:", bg=_COLORS["card"], fg=_COLORS["muted"], width=6, anchor="w", font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.engine_var = tk.StringVar(value="auto")
        ttk.Radiobutton(r2, text="智能 UIA+视觉发送人", variable=self.engine_var, value="auto").pack(side="left", padx=4)
        ttk.Radiobutton(r2, text="纯离线 OCR", variable=self.engine_var, value="ocr").pack(side="left", padx=4)

        r3 = ttk.Frame(card, style="Card.TFrame")
        r3.pack(fill="x", **pad)
        tk.Label(r3, text="格式:", bg=_COLORS["card"], fg=_COLORS["muted"], width=6, anchor="w", font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.fmt_var = tk.StringVar(value="txt")
        for label, val in (("TXT", "txt"), ("Markdown", "md"), ("JSON", "json")):
            ttk.Radiobutton(r3, text=label, variable=self.fmt_var, value=val).pack(side="left", padx=4)

        r4 = ttk.Frame(card, style="Card.TFrame")
        r4.pack(fill="x", **pad)
        tk.Label(r4, text="目录:", bg=_COLORS["card"], fg=_COLORS["muted"], width=6, anchor="w", font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.dir_path_var = tk.StringVar(value=str(self.export_dir))
        tk.Label(r4, textvariable=self.dir_path_var, bg=_COLORS["card"], fg=_COLORS["text"], anchor="w", font=("Consolas", 8)).pack(side="left", fill="x", expand=True)
        ttk.Button(r4, text="更改...", command=self._choose_export_dir).pack(side="right")

    def _combined_file(self) -> Path:
        fmt = (self.fmt_var.get() or "txt").strip().lower()
        name = "all_merged_exports.jsonl" if fmt == "json" else ("all_merged_exports.md" if fmt == "md" else "all_merged_exports.txt")
        return self.export_dir / name

    def _choose_export_dir(self) -> None:
        chosen = filedialog.askdirectory(initialdir=str(self.export_dir), title="选择聊天记录导出目录")
        if chosen:
            self.export_dir = Path(chosen)
            self.dir_path_var.set(str(self.export_dir))
            self.log(f"▶ 已切换导出目录: {self.export_dir}")

    def log(self, msg: str) -> None:
        try:
            self.export_dir.mkdir(parents=True, exist_ok=True)
            with (self.export_dir / "exporter_run.log").open("a", encoding="utf-8") as fh:
                fh.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
        except Exception:
            pass
        tag = "ok" if "✅" in msg else ("warn" if "⚠️" in msg else ("err" if ("出错" in msg or "❌" in msg) else ("info" if "▶" in msg else "")))

        def _append():
            self.log_box.insert("end", msg + "\n", (tag,) if tag else ())
            self.log_box.see("end")

        self.root.after(0, _append)

    def _set_badge(self, text: str, bg: str, fg: str) -> None:
        self.badge_var.set(text)
        self.badge.config(bg=bg, fg=fg)

    def _poll_cursor_and_hotkey(self) -> None:
        try:
            if not self.is_exporting:
                hwnd, title, proc, pos = get_window_under_cursor()
                is_wx = proc.lower() in {"weixin.exe", "wechat.exe"}
                if hwnd == self.self_hwnd:
                    self._set_badge("● 待命", "#E2E8F0", _COLORS["muted"])
                    self.aim_var.set("将鼠标移至微信窗口：F8 抓当前窗 | F9 递归连抓卡片")
                    self.aim_lbl.config(fg=_COLORS["muted"])
                elif is_wx:
                    self._set_badge("● 已瞄准微信", _COLORS["accent_bg"], "#047857")
                    self.aim_var.set(f"已瞄准 [{title or proc}]：按 F8 抓单窗 | 按 F9 自动连抓所有卡片")
                    self.aim_lbl.config(fg="#047857")
                else:
                    self._set_badge("● 待命", "#E2E8F0", _COLORS["muted"])
                    self.aim_var.set(f"当前指针: {title or '(无标题)'} [{proc or '?'}] — 请移至微信窗口")
                    self.aim_lbl.config(fg=_COLORS["muted"])

                f8_now, f9_now = is_f8_pressed(), is_f9_pressed()
                if f8_now and not self._prev_f8:
                    if not hwnd or hwnd == self.self_hwnd:
                        self.log("⚠️ 请把鼠标移到微信聊天记录窗口内再按 F8。")
                        winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
                    else:
                        self._start_capture(hwnd, title or proc or "微信窗口", pos)
                elif f9_now and not self._prev_f9:
                    if not hwnd or hwnd == self.self_hwnd:
                        self.log("⚠️ 请把鼠标移到含【聊天记录】卡片的微信窗口内再按 F9。")
                        winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
                    else:
                        self._start_batch_crawl(hwnd, title or proc or "微信窗口", pos)
                self._prev_f8, self._prev_f9 = f8_now, f9_now
        except Exception:
            pass
        self.root.after(180, self._poll_cursor_and_hotkey)

    def _run_worker(self, label: str, task_fn, on_done) -> None:
        if self.is_exporting:
            return
        self.is_exporting = True
        self.stop_event.clear()
        self.btn_stop.config(state="normal")
        self._set_badge("● 抓取中", "#FEF3C7", _COLORS["warn"])
        self.log(f"▶ 开始{label}（过程中请勿动鼠标，按 ESC 可随时停止）...")

        def _worker():
            try:
                self.root.after(0, self.root.iconify)
                time.sleep(0.25)
                result = task_fn()
                on_done(result)
                self.root.after(0, lambda: self.stat_var.set(f"已导出 {self.segment_count} 段 · {self.total_count} 条消息  |  F8 单窗 · F9 全自动连抓"))
            except Exception as exc:
                self.log(f"❌ {label}出错: {exc}\n{traceback.format_exc().strip()}")
            finally:
                self.is_exporting = False
                self.root.after(0, lambda: (self.root.deiconify(), self.btn_stop.config(state="disabled"), self._set_badge("● 待命", "#E2E8F0", _COLORS["muted"])))

        threading.Thread(target=_worker, daemon=True).start()

    def _start_capture(self, hwnd: int, title: str, anchor_pos: tuple[int, int]) -> None:
        def _done(res: dict) -> None:
            if res.get("is_shell_warning"):
                self.log("⚠️ 刚才抓到的是外层【聊天记录】壳子！请点开子窗按 F8，或直接在此列表按 F9 自动连抓。")
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
                return
            self.segment_count += 1
            self.total_count += res["message_count"]
            reason_map = {"bottom": "已自动到底部", "stopped": "手动停止", "max_pages": "达到页数上限", "window_closed": "窗口已关闭"}
            reason_txt = reason_map.get(res.get("stop_reason", ""), res.get("stop_reason", ""))
            senders_txt = "、".join(res.get("senders") or []) or "未识别"
            self.log(f"✅ 第 {self.segment_count} 段完成 ({res['message_count']} 条, {res['engine_used']}, {reason_txt}, 发言人: {senders_txt})")
            winsound.MessageBeep(winsound.MB_OK)

        self._run_worker(
            f"单窗抓取 [{title}]",
            lambda: export_window_chat(
                hwnd, title, direction=self.dir_var.get(), engine_mode=self.engine_var.get(),
                max_pages=1500, stop_flag=self.stop_event, log_fn=self.log, output_dir=self.export_dir,
                anchor_pos=anchor_pos, combined_file=self._combined_file(), export_format=self.fmt_var.get(),
            ),
            _done,
        )

    def _start_batch_crawl(self, hwnd: int, title: str, anchor_pos: tuple[int, int]) -> None:
        def _done(stats: dict) -> None:
            segs, msgs = stats["exported_segments"], stats["total_messages"]
            self.segment_count += segs
            self.total_count += msgs
            skip_txt = f"，跳过 {stats['skipped_cards']} 张" if stats.get("skipped_cards") else ""
            self.log(f"✅ F9 连抓完成：共 {segs} 个子窗口 / {msgs} 条消息{skip_txt}！")
            winsound.MessageBeep(winsound.MB_OK)

        self._run_worker(
            f"F9 全自动连抓 [{title}]",
            lambda: crawl_nested_chat_cards(
                hwnd, title, direction=self.dir_var.get(), engine_mode=self.engine_var.get(),
                anchor_pos=anchor_pos, stop_flag=self.stop_event, log_fn=self.log,
                output_dir=self.export_dir, combined_file=self._combined_file(), export_format=self.fmt_var.get(),
            ),
            _done,
        )

    def _start_scan_open_windows(self) -> None:
        def _done(stats: dict) -> None:
            segs, msgs = stats["exported_segments"], stats["total_messages"]
            self.segment_count += segs
            self.total_count += msgs
            self.log(f"✅ 已扫完当前打开子窗：共 {segs} 个窗口 / {msgs} 条消息！")
            winsound.MessageBeep(winsound.MB_OK)

        self._run_worker(
            "一键扫已开子窗",
            lambda: scan_open_chat_record_windows(
                engine_mode=self.engine_var.get(), stop_flag=self.stop_event, log_fn=self.log,
                output_dir=self.export_dir, combined_file=self._combined_file(),
                export_format=self.fmt_var.get(), exclude_hwnds={self.self_hwnd},
            ),
            _done,
        )

    def stop_export(self) -> None:
        self.stop_event.set()
        self.log("⚠️ 已请求停止抓取，正在收尾保存...")

    def clear_combined(self) -> None:
        comb = self._combined_file()
        if comb.exists() and not messagebox.askyesno("确认", f"确定清空『{comb.name}』并从第 0 段重新计数吗？"):
            return
        if comb.exists():
            comb.unlink()
        self.segment_count, self.total_count = 0, 0
        self.stat_var.set("已导出 0 段 · 0 条消息  |  F8 单窗 · F9 全自动连抓")
        self.log("已清空汇总文件，准备重新抓取。")

    def open_export_dir(self) -> None:
        self.export_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(str(self.export_dir))


def main() -> None:
    """Launch the single-instance WeChat Chat Exporter Tkinter window."""
    global _SINGLETON_MUTEX
    _SINGLETON_MUTEX = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\WeChatChatExporterSingleton")
    if ctypes.windll.kernel32.GetLastError() == 183:
        tmp = tk.Tk()
        tmp.withdraw()
        messagebox.showwarning("已有实例在运行", "导出工具已经在运行了，请勿重复打开以免热键冲突。")
        tmp.destroy()
        return
    enable_dpi_awareness()
    root = tk.Tk()
    WeChatExporterApp(root)
    root.mainloop()
