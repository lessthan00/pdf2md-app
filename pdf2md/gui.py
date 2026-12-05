"""tkinter 界面：拖放、批量队列、进度、取消、引擎状态。"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
import queue
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import APP_NAME, APP_TITLE, __version__
from .engine import (ConversionJob, Engine, discover_engine, find_llama_server,
                     install_engine, mode_needs_llama, probe_engine,
                     resolve_llama_path, smoke_engine, uv_path)
from .md2html import render_html
from .llama import install_balanced_stack
from . import runlog
from .settings import data_dir, engine_dir, load_settings, log_dir, log_file, save_settings
from .text import human_duration, human_size, pages_to_marker, parse_page_spec

BG = "#f4f6f9"
CARD = "#ffffff"
BORDER = "#e4e8ee"
TEXT = "#1f2937"
MUTED = "#6b7280"
PRIMARY = "#2f6fed"
PRIMARY_HOVER = "#255ee0"
GOOD = "#0f9d58"
BAD = "#d93025"
WARN = "#b26a00"

# 引擎设置要一眼看见：橙色按钮 + 红色告警；llama-server 的提示用暖橙底色。
VIVID = "#ea580c"
VIVID_HOVER = "#c2410c"
DANGER = "#dc2626"
DANGER_HOVER = "#b91c1c"
LLAMA_BG = "#fff4e6"
LLAMA_FG = "#b45309"
LLAMA_INSTALL = "#0ea5e9"
LLAMA_INSTALL_HOVER = "#0284c7"
LLAMA_URL = "https://github.com/ggml-org/llama.cpp/releases"

MODE_CHOICES = [
    ("快速（CPU 推荐）", "fast"),
    ("均衡（表格/公式更强、更慢）", "balanced"),
    ("无 OCR（只要文字层、最快）", "no_ocr"),
]


def _resource(*parts: str) -> Path:
    from . import APP_ROOT

    return APP_ROOT.joinpath(*parts)


def _round_rect(canvas: tk.Canvas, x1, y1, x2, y2, r, **kwargs):
    points = [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
        x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, **kwargs)


class DropInterceptor:
    """用 Win32 的 WM_DROPFILES 实现拖放，免掉额外依赖。

    这里必须把每个 Win32 函数的 argtypes/restype 都写死：64 位下指针一旦被
    ctypes 当成 c_int 截断，CallWindowProcW 就会把进程写崩。
    """

    WM_DROPFILES = 0x0233
    GWLP_WNDPROC = -4

    _LRESULT = ctypes.c_ssize_t
    _WNDPROC = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t,
        ctypes.wintypes.HWND,
        ctypes.wintypes.UINT,
        ctypes.wintypes.WPARAM,
        ctypes.wintypes.LPARAM,
    )

    def __init__(self, hwnd: int, callback):
        self._callback = callback
        self._hwnd = ctypes.wintypes.HWND(hwnd)
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        self._bind_api()

        self._old = self._user32.GetWindowLongPtrW(self._hwnd, self.GWLP_WNDPROC)
        self._proc = self._WNDPROC(self._handle)
        self._user32.SetWindowLongPtrW(self._hwnd, self.GWLP_WNDPROC, self._proc)
        self._shell32.DragAcceptFiles(self._hwnd, True)

    def _bind_api(self) -> None:
        user32, shell32 = self._user32, self._shell32
        pointer = ctypes.wintypes.HANDLE
        user32.GetWindowLongPtrW.argtypes = [pointer, ctypes.c_int]
        user32.GetWindowLongPtrW.restype = ctypes.c_void_p
        user32.SetWindowLongPtrW.argtypes = [pointer, ctypes.c_int, self._WNDPROC]
        user32.SetWindowLongPtrW.restype = ctypes.c_void_p
        user32.CallWindowProcW.argtypes = [
            ctypes.c_void_p,
            ctypes.wintypes.HWND,
            ctypes.wintypes.UINT,
            ctypes.wintypes.WPARAM,
            ctypes.wintypes.LPARAM,
        ]
        user32.CallWindowProcW.restype = self._LRESULT

        shell32.DragAcceptFiles.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.BOOL]
        shell32.DragAcceptFiles.restype = None
        shell32.DragQueryFileW.argtypes = [
            ctypes.c_void_p, ctypes.wintypes.UINT, ctypes.wintypes.LPWSTR, ctypes.wintypes.UINT,
        ]
        shell32.DragQueryFileW.restype = ctypes.wintypes.UINT
        shell32.DragFinish.argtypes = [ctypes.c_void_p]
        shell32.DragFinish.restype = None

    def _handle(self, hwnd, msg, wparam, lparam):
        if msg == self.WM_DROPFILES:
            try:
                paths = self._read_files(wparam)
            except OSError:
                paths = []
            finally:
                self._shell32.DragFinish(ctypes.c_void_p(wparam))
            if paths:
                try:
                    self._callback(paths)
                except Exception:  # noqa: BLE001 - 拖放出错不能连累窗口过程
                    pass
            return 0
        return self._user32.CallWindowProcW(ctypes.c_void_p(self._old), hwnd, msg, wparam, lparam)

    def _read_files(self, hdrop) -> list[str]:
        handle = ctypes.c_void_p(hdrop)
        count = self._shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0)
        result: list[str] = []
        for index in range(int(count)):
            length = int(self._shell32.DragQueryFileW(handle, index, None, 0))
            buffer = ctypes.create_unicode_buffer(length + 1)
            self._shell32.DragQueryFileW(handle, index, buffer, length + 1)
            if buffer.value:
                result.append(buffer.value)
        return result


class PDF2MDApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.settings = load_settings()
        self.log_path = runlog.configure(log_file())
        self.files: list[Path] = []
        self.outputs: dict[int, list[Path]] = {}
        self.engine: Engine | None = None
        self.llama_server: Path | None = None
        self.engine_checking = False
        self.queue: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self.current_job: ConversionJob | None = None
        self.cancel_event = threading.Event()
        self._drop = None

        root.title(APP_TITLE)
        root.geometry(self.settings.get("window", "1040x740"))
        root.minsize(920, 640)
        root.configure(bg=BG)
        try:
            root.iconbitmap(default=str(_resource("pdf2md.ico")))
        except tk.TclError:
            pass

        self._init_style()
        self._build()
        self._load_state()
        self._bind_drop()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.after(80, self._drain)
        self.root.after(200, self._check_engine_async)

    # ------------------------------------------------------------- 外观
    def _init_style(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        default_font = ("Microsoft YaHei UI", 9)
        self.root.option_add("*Font", default_font)
        style.configure(".", font=default_font, background=CARD, foreground=TEXT)
        style.configure("TFrame", background=CARD)
        style.configure("Page.TFrame", background=BG)
        style.configure("TLabel", background=CARD, foreground=TEXT)
        style.configure("Muted.TLabel", background=CARD, foreground=MUTED, font=("Microsoft YaHei UI", 8))
        style.configure("Title.TLabel", background=BG, foreground=TEXT, font=("Microsoft YaHei UI", 15, "bold"))
        style.configure("Sub.TLabel", background=BG, foreground=MUTED, font=("Microsoft YaHei UI", 9))
        style.configure("Section.TLabel", background=CARD, foreground=MUTED,
                        font=("Microsoft YaHei UI", 8, "bold"))
        style.configure("TCheckbutton", background=CARD, foreground=TEXT, padding=(0, 2))
        style.map("TCheckbutton", background=[("active", CARD)])
        style.configure("TRadiobutton", background=CARD, foreground=TEXT, padding=(0, 2))
        style.map("TRadiobutton", background=[("active", CARD)])
        style.configure("TButton", padding=(10, 5), background=CARD, bordercolor=BORDER,
                        focuscolor=CARD, relief="flat")
        style.map("TButton", background=[("active", "#f3f5f8")])
        style.configure("Accent.TButton", padding=(18, 8), background=PRIMARY, foreground="white",
                        bordercolor=PRIMARY, font=("Microsoft YaHei UI", 9, "bold"))
        style.map("Accent.TButton",
                  background=[("disabled", "#b9c7e8"), ("active", PRIMARY_HOVER)],
                  foreground=[("disabled", "#f4f7ff")])
        style.configure("TEntry", fieldbackground=CARD, bordercolor=BORDER, padding=(6, 4))
        style.configure("TCombobox", fieldbackground=CARD, bordercolor=BORDER, padding=(6, 3),
                        background=CARD, arrowcolor=MUTED)
        style.map("TCombobox", fieldbackground=[("readonly", CARD)])
        style.configure("Treeview", background=CARD, fieldbackground=CARD, foreground=TEXT,
                        rowheight=30, borderwidth=0)
        style.configure("Treeview.Heading", background="#fafbfc", foreground=MUTED,
                        font=("Microsoft YaHei UI", 8, "bold"), relief="flat", padding=(6, 6))
        style.map("Treeview.Heading", background=[("active", "#f3f5f8")])
        style.map("Treeview", background=[("selected", "#e8f0fe")], foreground=[("selected", TEXT)])
        style.configure("Horizontal.TProgressbar", background=PRIMARY, troughcolor="#e9edf3",
                        bordercolor="#e9edf3", lightcolor=PRIMARY, darkcolor=PRIMARY, thickness=8)

    def _card(self, parent) -> tk.Frame:
        return tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1, bd=0)

    def _build(self) -> None:
        page = ttk.Frame(self.root, style="Page.TFrame", padding=(16, 12, 16, 10))
        page.pack(fill="both", expand=True)
        page.columnconfigure(0, weight=1)
        page.rowconfigure(3, weight=1)

        # 头部
        header = ttk.Frame(page, style="Page.TFrame")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        logo = tk.Canvas(header, width=42, height=42, bg=BG, highlightthickness=0)
        logo.pack(side="left")
        _round_rect(logo, 2, 2, 40, 40, 10, fill=PRIMARY, outline="")
        logo.create_rectangle(12, 9, 28, 27, fill="white", outline="")
        for i in range(3):
            logo.create_line(15, 13 + i * 5, 25, 13 + i * 5, fill="#c9d4ea")
        logo.create_rectangle(18, 27, 22, 33, fill="#f59e0b", outline="")
        logo.create_polygon(15, 32, 25, 32, 20, 37, fill="#f59e0b", outline="")

        titles = ttk.Frame(header, style="Page.TFrame")
        titles.pack(side="left", padx=(10, 0))
        ttk.Label(titles, text=APP_NAME, style="Title.TLabel").pack(anchor="w")
        ttk.Label(titles, text="PDF → Markdown / HTML · 本地转换 · 引擎按需加载",
                  style="Sub.TLabel").pack(anchor="w")

        self.engine_dot = tk.Label(header, text="●", bg=BG, fg=MUTED, font=("Segoe UI", 12))
        self.engine_dot.pack(side="right", padx=(6, 4))
        self.engine_label = tk.Label(header, text="正在检测引擎…", bg=BG, fg=MUTED,
                                     font=("Microsoft YaHei UI", 9))
        self.engine_label.pack(side="right")
        self.engine_btn = tk.Button(
            header, text="⚙ 引擎设置", command=self._open_engine_dialog,
            bg=VIVID, fg="white", activebackground=VIVID_HOVER, activeforeground="white",
            relief="flat", bd=0, cursor="hand2", font=("Microsoft YaHei UI", 9, "bold"),
            padx=14, pady=6, highlightthickness=0,
        )
        self.engine_btn.pack(side="right", padx=8)

        # 选项卡
        options = self._card(page)
        options.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        options.columnconfigure(1, weight=1)
        pad = {"padx": (16, 12), "pady": 9}

        ttk.Label(options, text="保存位置", style="Section.TLabel").grid(row=0, column=0, sticky="w", **pad)
        out_row = ttk.Frame(options)
        out_row.grid(row=0, column=1, sticky="ew", padx=(0, 16), pady=9)
        out_row.columnconfigure(2, weight=1)
        self.out_mode = tk.StringVar(value="source")
        ttk.Radiobutton(out_row, text="源文件旁", value="source", variable=self.out_mode,
                        command=self._sync_out_mode).grid(row=0, column=0, padx=(0, 12))
        ttk.Radiobutton(out_row, text="指定目录", value="custom", variable=self.out_mode,
                        command=self._sync_out_mode).grid(row=0, column=1, padx=(0, 12))
        self.out_entry = ttk.Entry(out_row)
        self.out_entry.grid(row=0, column=2, sticky="ew")
        self.browse_btn = ttk.Button(out_row, text="浏览…", width=7, command=self._choose_out_dir)
        self.browse_btn.grid(row=0, column=3, padx=(8, 0))

        ttk.Label(options, text="输出格式", style="Section.TLabel").grid(row=1, column=0, sticky="w", **pad)
        fmt_row = ttk.Frame(options)
        fmt_row.grid(row=1, column=1, sticky="ew", padx=(0, 16), pady=9)
        self.fmt_md = tk.BooleanVar(value=True)
        self.fmt_html = tk.BooleanVar(value=True)
        ttk.Checkbutton(fmt_row, text="Markdown", variable=self.fmt_md).pack(side="left", padx=(0, 16))
        ttk.Checkbutton(fmt_row, text="HTML（带目录）", variable=self.fmt_html).pack(side="left", padx=(0, 16))
        self.inline_images = tk.BooleanVar(value=False)
        ttk.Checkbutton(fmt_row, text="HTML 内嵌图片", variable=self.inline_images).pack(side="left")

        ttk.Label(options, text="转换模式", style="Section.TLabel").grid(row=2, column=0, sticky="w", **pad)
        mode_row = ttk.Frame(options)
        mode_row.grid(row=2, column=1, sticky="ew", padx=(0, 16), pady=9)
        self.mode_combo = ttk.Combobox(mode_row, state="readonly", width=30,
                                       values=[label for label, _ in MODE_CHOICES])
        self.mode_combo.pack(side="left")
        self.mode_combo.bind("<<ComboboxSelected>>", self._on_mode_selected)
        ttk.Label(mode_row, text="页码范围", style="Section.TLabel").pack(side="left", padx=(18, 8))
        self.pages_entry = ttk.Entry(mode_row, width=18)
        self.pages_entry.pack(side="left")
        ttk.Label(mode_row, text="留空=全部，如 1-5,8", style="Muted.TLabel").pack(side="left", padx=(8, 0))

        ttk.Label(options, text="其他", style="Section.TLabel").grid(row=3, column=0, sticky="w", **pad)
        misc_row = ttk.Frame(options)
        misc_row.grid(row=3, column=1, sticky="ew", padx=(0, 16), pady=9)
        self.extract_images = tk.BooleanVar(value=True)
        ttk.Checkbutton(misc_row, text="提取图片", variable=self.extract_images).pack(side="left", padx=(0, 16))
        self.keep_headers = tk.BooleanVar(value=False)
        ttk.Checkbutton(misc_row, text="保留页眉页脚", variable=self.keep_headers).pack(side="left", padx=(0, 16))
        ttk.Label(misc_row, text="同名文件", style="Section.TLabel").pack(side="left")
        self.overwrite_combo = ttk.Combobox(misc_row, state="readonly", width=10,
                                            values=["自动改名", "覆盖", "跳过"])
        self.overwrite_combo.current(0)
        self.overwrite_combo.pack(side="left", padx=(8, 0))

        # 均衡/精准模式的 llama-server 提示（平时藏着，选中需要它的模式且没配置时出现）
        self.llama_hint = tk.Label(
            options, text="", bg=LLAMA_BG, fg=LLAMA_FG, anchor="w",
            padx=10, pady=7, font=("Microsoft YaHei UI", 8),
            justify="left", wraplength=900,
        )
        self.llama_hint.grid(row=4, column=0, columnspan=2, sticky="ew", padx=16, pady=(0, 10))
        self.llama_hint.grid_remove()

        # 文件卡
        files_card = self._card(page)
        files_card.grid(row=2, column=0, sticky="nsew", pady=(0, 10))
        files_card.columnconfigure(0, weight=1)
        files_card.rowconfigure(1, weight=1)
        page.rowconfigure(2, weight=1)

        toolbar = ttk.Frame(files_card)
        toolbar.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 6))
        ttk.Button(toolbar, text="＋ 添加 PDF", command=self.add_files).pack(side="left")
        ttk.Button(toolbar, text="添加文件夹", command=self.add_folder).pack(side="left", padx=6)
        ttk.Button(toolbar, text="移除选中", command=self.remove_selected).pack(side="left")
        ttk.Button(toolbar, text="清空", command=self.clear_files).pack(side="left", padx=6)
        self.count_label = ttk.Label(toolbar, text="还没有文件", style="Muted.TLabel")
        self.count_label.pack(side="right")

        table_wrap = ttk.Frame(files_card)
        table_wrap.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        table_wrap.columnconfigure(0, weight=1)
        table_wrap.rowconfigure(0, weight=1)
        self.table = ttk.Treeview(table_wrap, columns=("file", "status", "time", "out"),
                                  show="headings", selectmode="extended")
        self.table.heading("file", text="文件", anchor="w")
        self.table.heading("status", text="状态", anchor="center")
        self.table.heading("time", text="耗时", anchor="center")
        self.table.heading("out", text="输出", anchor="w")
        self.table.column("file", width=430, anchor="w")
        self.table.column("status", width=90, anchor="center", stretch=False)
        self.table.column("time", width=80, anchor="center", stretch=False)
        self.table.column("out", width=220, anchor="w")
        self.table.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(table_wrap, orient="vertical", command=self.table.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.table.configure(yscrollcommand=scroll.set)
        self.table.tag_configure("ok", foreground=GOOD)
        self.table.tag_configure("fail", foreground=BAD)
        self.table.tag_configure("skip", foreground=WARN)
        self.table.bind("<Double-1>", self._open_row)
        self.table.bind("<Button-3>", self._row_menu)
        self.empty_hint = tk.Label(self.table, text="把 PDF 拖到这里，或点“添加 PDF”",
                                   bg=CARD, fg="#9aa3af", font=("Microsoft YaHei UI", 10))
        self.empty_hint.place(relx=0.5, rely=0.45, anchor="center")

        # 日志
        log_card = self._card(page)
        log_card.grid(row=3, column=0, sticky="ew", pady=(0, 10))
        log_card.columnconfigure(0, weight=1)
        self.log_text = tk.Text(log_card, height=7, bg="#0f172a", fg="#cbd5e1", bd=0,
                                font=("Cascadia Mono", 8), padx=10, pady=8, wrap="none")
        self.log_text.grid(row=0, column=0, sticky="ew")
        log_scroll = ttk.Scrollbar(log_card, orient="vertical", command=self.log_text.yview)
        log_scroll.grid(row=0, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=log_scroll.set, state="disabled")

        # 底部
        bottom = ttk.Frame(page, style="Page.TFrame")
        bottom.grid(row=4, column=0, sticky="ew")
        bottom.columnconfigure(1, weight=1)
        self.status_label = ttk.Label(bottom, text="就绪", style="Sub.TLabel")
        self.status_label.grid(row=0, column=0, sticky="w", padx=(2, 12))
        self.progress = ttk.Progressbar(bottom, mode="determinate", maximum=100)
        self.progress.grid(row=0, column=1, sticky="ew", padx=(0, 12))
        self.log_btn = ttk.Button(bottom, text="日志", command=self.open_log_dir)
        self.log_btn.grid(row=0, column=2, padx=(0, 8))
        self.open_out_btn = ttk.Button(bottom, text="打开输出目录", command=self.open_output_dir)
        self.open_out_btn.grid(row=0, column=2, padx=(0, 8))
        self.cancel_btn = ttk.Button(bottom, text="取消", command=self.cancel, state="disabled")
        self.cancel_btn.grid(row=0, column=3, padx=(0, 8))
        self.start_btn = ttk.Button(bottom, text="开始转换", style="Accent.TButton",
                                    command=self.start, state="disabled")
        self.start_btn.grid(row=0, column=4)

    # ------------------------------------------------------------- 状态
    def _bind_drop(self) -> None:
        if os.name != "nt":
            return
        self.root.update_idletasks()
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.GetParent.argtypes = [ctypes.wintypes.HWND]
            user32.GetParent.restype = ctypes.wintypes.HWND
            hwnd = user32.GetParent(ctypes.wintypes.HWND(self.root.winfo_id()))
            if not hwnd:
                hwnd = self.root.winfo_id()
            self._drop = DropInterceptor(int(hwnd), self._on_drop_paths)
        except Exception:  # noqa: BLE001 - 拖放失败不影响其它功能
            self._drop = None

    def _on_drop_paths(self, paths: list[str]) -> None:
        found: list[Path] = []
        for raw in paths:
            path = Path(raw)
            if path.is_dir():
                found.extend(sorted(path.rglob("*.pdf")))
            elif path.suffix.lower() == ".pdf":
                found.append(path)
        if found:
            self._add_paths(found)

    # ------------------------------------------------------------- 引擎
    def _check_engine_async(self) -> None:
        if self.engine_checking:
            return
        self.engine_checking = True
        threading.Thread(target=self._check_engine, daemon=True).start()

    def _check_engine(self) -> None:
        try:
            engine = discover_engine(
                self.settings.get("engine_python", ""),
                self.settings.get("engine_dir") or None,
            )
        except Exception:  # noqa: BLE001
            engine = None
        try:
            llama = find_llama_server(self.settings.get("llama_server", ""))
        except Exception:  # noqa: BLE001
            llama = None
        self.queue.put(("engine", engine))
        self.queue.put(("llama", llama))

    def _apply_engine(self, engine: Engine | None) -> None:
        self.engine_checking = False
        self.engine = engine
        if engine:
            self.engine_dot.configure(fg=GOOD)
            self.engine_label.configure(text=f"引擎：{engine.label}", fg=MUTED)
            self.settings["engine_python"] = str(engine.python)
            save_settings(self.settings)
            threading.Thread(target=self._smoke_engine, args=(engine,), daemon=True).start()
        else:
            self.engine_dot.configure(fg=BAD)
            self.engine_label.configure(text="还没准备转换引擎 · 点“引擎设置”", fg=BAD)
        self._refresh_engine_btn()
        self._refresh_llama_hint()
        self._refresh_start()

    def _refresh_engine_btn(self) -> None:
        """引擎没准备好时把“引擎设置”按钮变成红色告警，省得用户找不到。"""
        try:
            if self.engine is None:
                self.engine_btn.configure(text="⚠ 引擎设置", bg=DANGER,
                                          activebackground=DANGER_HOVER)
            else:
                self.engine_btn.configure(text="⚙ 引擎设置", bg=VIVID,
                                          activebackground=VIVID_HOVER)
        except tk.TclError:
            pass

    def _refresh_llama_hint(self) -> None:
        mode = MODE_CHOICES[self.mode_combo.current()][1]
        try:
            if mode_needs_llama(mode) and self.llama_server is None:
                self.llama_hint.configure(
                    text=("⚠ 均衡/精准模式需要 llama-server：当前没找到。"
                          "到“引擎设置”里点“一键安装”（llama-server + 模型，约 1.4 GB，自动换镜像）；"
                          "模型在转换时再下（约 2–3 GB）。也可以改用“快速”/“无 OCR”模式。"))
                self.llama_hint.grid()
            else:
                self.llama_hint.grid_remove()
        except tk.TclError:
            pass

    def _apply_llama(self, llama: Path | None) -> None:
        self.llama_server = llama
        self._refresh_llama_hint()
        self._refresh_start()

    def _revert_mode(self) -> None:
        values = [value for _, value in MODE_CHOICES]
        mode = self.settings.get("mode", "fast")
        self.mode_combo.current(values.index(mode) if mode in values else 0)

    def _on_mode_selected(self, _event=None) -> None:
        """选模式前先检查依赖：均衡/精准要 llama-server，其他模式要引擎。"""
        mode = MODE_CHOICES[self.mode_combo.current()][1]
        if mode_needs_llama(mode):
            if self.llama_server is None:
                self.llama_server = find_llama_server(self.settings.get("llama_server", ""))
            if self.llama_server is None:
                if messagebox.askyesno(
                        APP_NAME,
                        "“均衡/精准”模式需要 llama-server，当前没有找到。\n\n"
                        "“引擎设置”里可以一键安装 llama-server 和模型（约 1.4 GB），装完就能用。"
                        "不想装的话可以继续用“快速”模式。\n\n现在打开“引擎设置”吗？"):
                    self._open_engine_dialog()
                self._revert_mode()
                return
        elif self.engine is None and not self.engine_checking:
            if messagebox.askyesno(
                    APP_NAME,
                    "还没有准备转换引擎。\n\n"
                    "先在“引擎设置”里准备引擎（首次约 600 MB），否则转换跑不起来。"
                    "\n\n现在打开“引擎设置”吗？"):
                self._open_engine_dialog()
            self._revert_mode()
            return
        self.settings["mode"] = mode
        self._refresh_llama_hint()
        self._refresh_start()

    def _after_engine_dialog(self) -> None:
        """引擎设置关掉后刷新按钮/提示（用户可能刚配好 llama-server）。"""
        self.llama_server = find_llama_server(self.settings.get("llama_server", ""))
        self._refresh_engine_btn()
        self._refresh_llama_hint()
        self._refresh_start()

    def _smoke_engine(self, engine: Engine) -> None:
        ok, note = smoke_engine(engine)
        self.queue.put(("engine_smoke", ok, note))

    def _open_engine_dialog(self) -> None:
        EngineDialog(self.root, self)

    # ------------------------------------------------------------- 文件
    def add_files(self) -> None:
        paths = filedialog.askopenfilenames(
            title="选择 PDF", filetypes=[("PDF 文件", "*.pdf")],
            initialdir=self.settings.get("last_dir") or str(Path.home()),
        )
        if paths:
            self._add_paths([Path(p) for p in paths])

    def add_folder(self) -> None:
        folder = filedialog.askdirectory(title="选择文件夹",
                                         initialdir=self.settings.get("last_dir") or str(Path.home()))
        if folder:
            found = sorted(Path(folder).rglob("*.pdf"))
            if found:
                self._add_paths(found)
            else:
                messagebox.showinfo(APP_NAME, "这个文件夹里没有 PDF")

    def _add_paths(self, paths: list[Path]) -> None:
        if self.worker and self.worker.is_alive():
            return
        known = {str(p) for p in self.files}
        added = 0
        for path in paths:
            if path.suffix.lower() != ".pdf" or str(path) in known:
                continue
            known.add(str(path))
            self.files.append(path)
            self.table.insert("", "end", iid=str(len(self.files) - 1),
                              values=(path.name, "等待", "-", "-"))
            added += 1
        if added:
            self.settings["last_dir"] = str(paths[0].parent)
            self._refresh_count()

    def _refresh_count(self) -> None:
        count = len(self.files)
        self.count_label.configure(text=f"共 {count} 个文件" if count else "还没有文件")
        self.empty_hint.place_forget() if count else self.empty_hint.place(
            relx=0.5, rely=0.45, anchor="center")
        self._refresh_start()

    def remove_selected(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        for item in self.table.selection():
            index = int(item)
            if 0 <= index < len(self.files):
                self.files[index] = None  # type: ignore[assignment]
            self.table.delete(item)
        self.files = [p for p in self.files if p is not None]
        self._rebuild_ids()
        self._refresh_count()

    def _rebuild_ids(self) -> None:
        rows = [self.table.item(item, "values") for item in self.table.get_children()]
        self.table.delete(*self.table.get_children())
        self.outputs.clear()
        for index, values in enumerate(rows):
            self.table.insert("", "end", iid=str(index), values=values)

    def clear_files(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        self.table.delete(*self.table.get_children())
        self.files.clear()
        self.outputs.clear()
        self.progress["value"] = 0
        self._refresh_count()

    # ------------------------------------------------------------- 选项
    def _sync_out_mode(self) -> None:
        custom = self.out_mode.get() == "custom"
        state = "normal" if custom else "disabled"
        self.out_entry.configure(state=state)
        self.browse_btn.configure(state=state)

    def _choose_out_dir(self) -> None:
        folder = filedialog.askdirectory(title="选择输出目录",
                                         initialdir=self.out_entry.get() or str(Path.home()))
        if folder:
            self.out_mode.set("custom")
            self._sync_out_mode()
            self.out_entry.delete(0, "end")
            self.out_entry.insert(0, folder)

    def _out_root(self) -> Path | None:
        if self.out_mode.get() != "custom":
            return None
        value = self.out_entry.get().strip()
        return Path(value) if value else None

    def _load_state(self) -> None:
        self.out_mode.set("custom" if self.settings.get("out_mode") == "custom" else "source")
        # 先切到可编辑状态再写：ttk.Entry 在 disabled 时会静默忽略 insert，
        # 之前就是先写后切导致"指定目录"启动后丢了。
        self._sync_out_mode()
        if self.settings.get("out_dir"):
            self.out_entry.delete(0, "end")
            self.out_entry.insert(0, self.settings["out_dir"])
        self.pages_entry.insert(0, self.settings.get("pages", ""))
        mode = self.settings.get("mode", "fast")
        labels = [label for label, value in MODE_CHOICES]
        values = [value for _, value in MODE_CHOICES]
        self.mode_combo.current(values.index(mode) if mode in values else 0)
        self.extract_images.set(bool(self.settings.get("extract_images", True)))
        self.inline_images.set(bool(self.settings.get("inline_images", False)))
        self.keep_headers.set(bool(self.settings.get("keep_headers", False)))
        self.fmt_md.set("md" in self.settings.get("formats", ["md", "html"]))
        self.fmt_html.set("html" in self.settings.get("formats", ["md", "html"]))
        overwrite = self.settings.get("overwrite", "rename")
        self.overwrite_combo.current({"rename": 0, "overwrite": 1, "skip": 2}.get(overwrite, 0))
        self._refresh_count()
        self._refresh_llama_hint()

    def _save_state(self) -> None:
        self.settings.update(
            out_mode=self.out_mode.get(),
            out_dir=self.out_entry.get().strip(),
            pages=self.pages_entry.get().strip(),
            mode=MODE_CHOICES[self.mode_combo.current()][1],
            formats=[v for v, on in (("md", self.fmt_md.get()), ("html", self.fmt_html.get())) if on] or ["md"],
            extract_images=self.extract_images.get(),
            inline_images=self.inline_images.get(),
            keep_headers=self.keep_headers.get(),
            overwrite=["rename", "overwrite", "skip"][self.overwrite_combo.current()],
            window=f"{self.root.winfo_width()}x{self.root.winfo_height()}",
        )
        save_settings(self.settings)

    # ------------------------------------------------------------- 转换
    def _refresh_start(self) -> None:
        mode = MODE_CHOICES[self.mode_combo.current()][1]
        needs_llama_ok = not mode_needs_llama(mode) or self.llama_server is not None
        ready = bool(self.files) and self.engine is not None and needs_llama_ok and not (
            self.worker and self.worker.is_alive())
        self.start_btn.configure(state="normal" if ready else "disabled")

    def start(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        if not self.engine:
            if messagebox.askyesno(
                    APP_NAME,
                    "还没有准备转换引擎。\n\n"
                    "程序会自动下载 uv、按需装 Python 3.12，再装 marker-pdf，"
                    "首次约 600 MB，只需要一次。现在开始准备吗？"):
                dialog = EngineDialog(self.root, self)
                dialog.auto_start()
            return
        if not self.files:
            return
        mode = MODE_CHOICES[self.mode_combo.current()][1]
        if mode_needs_llama(mode) and self.llama_server is None:
            if messagebox.askyesno(
                    APP_NAME,
                    "“均衡/精准”模式需要 llama-server，当前没有找到。\n\n"
                    "“引擎设置”里可以一键安装，或者改用“快速”/“无 OCR”模式。\n\n"
                    "现在打开“引擎设置”吗？"):
                self._open_engine_dialog()
            return
        formats = [v for v, on in (("md", self.fmt_md.get()), ("html", self.fmt_html.get())) if on]
        if not formats:
            messagebox.showwarning(APP_NAME, "至少要选一种输出格式。")
            return
        try:
            pages = pages_to_marker(parse_page_spec(self.pages_entry.get()))
        except ValueError as exc:
            messagebox.showwarning(APP_NAME, f"页码范围有问题：{exc}")
            return
        out_root = self._out_root()
        self._save_state()
        self.outputs.clear()
        self.cancel_event.clear()
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)
        self.status_label.configure(text="准备中…")
        self.start_btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self._log_clear()
        options = dict(
            mode=MODE_CHOICES[self.mode_combo.current()][1],
            pages=pages,
            no_images=not self.extract_images.get(),
            formats=formats,
            out_root=out_root,
            overwrite=["rename", "overwrite", "skip"][self.overwrite_combo.current()],
            inline_images=self.inline_images.get(),
            keep_headers=self.keep_headers.get(),
        )
        self.worker = threading.Thread(target=self._run_batch, args=(options,), daemon=True)
        self.worker.start()

    def cancel(self) -> None:
        self.cancel_event.set()
        job = self.current_job
        if job:
            job.cancel()
        self.status_label.configure(text="正在取消…")
        self.cancel_btn.configure(state="disabled")

    def _run_batch(self, options: dict) -> None:
        engine = self.engine
        assert engine is not None
        total = len(self.files)
        done = 0
        for index, source in enumerate(list(self.files)):
            if self.cancel_event.is_set():
                break
            self.queue.put(("row", index, "转换中", "-", "-"))
            out_root = options["out_root"] or source.parent
            target = self._target_folder(out_root, source, options["overwrite"])
            if target is None:
                self.queue.put(("row", index, "跳过", "-", "已存在，跳过"))
                continue

            info = {"elapsed": 0.0}

            def on_event(event: dict, index=index, info=info) -> None:
                kind = event.get("event")
                if kind == "progress":
                    self.queue.put(("progress", index, event.get("desc", ""),
                                    int(event.get("n", 0)), int(event.get("total", 0))))
                elif kind == "status":
                    self.queue.put(("status", event.get("message", "")))
                elif kind == "done":
                    info["elapsed"] = float(event.get("elapsed", 0) or 0)

            def on_log(line: str) -> None:
                self.queue.put(("log", line))

            job = ConversionJob(
                engine, source, out_root,
                mode=options["mode"], pages=options["pages"],
                no_images=options["no_images"],
                keep_headers_footers=options.get("keep_headers", False),
                llama_server=self.llama_server,
                on_event=on_event, on_log=on_log,
            )
            self.current_job = job
            self.queue.put(("status", f"正在转换 {index + 1}/{total}：{source.name}"))
            code = job.run()
            self.current_job = None
            if self.cancel_event.is_set():
                self.queue.put(("row", index, "已取消", "-", "-"))
                break
            if code != 0 or job.error:
                self.queue.put(("row", index, "失败", "-", job.error or "引擎异常"))
                continue

            folder = self._finalize_folder(job, out_root, source, target, options)
            outputs = [p for p in folder.glob("*") if p.suffix.lower() in (".md", ".html")]
            done += 1
            self.queue.put(("done", index, folder, outputs, info["elapsed"]))
        self.queue.put(("finished", done, total))

    def _target_folder(self, out_root: Path, source: Path, overwrite: str) -> Path | None:
        stem = source.stem
        candidate = out_root / stem
        if not candidate.exists():
            return candidate
        if overwrite == "skip":
            return None
        if overwrite == "overwrite":
            return candidate
        index = 2
        while (out_root / f"{stem} ({index})").exists():
            index += 1
        return out_root / f"{stem} ({index})"

    def _finalize_folder(self, job: ConversionJob, out_root: Path, source: Path,
                         target: Path, options: dict) -> Path:
        produced = job.outputs[0].parent if job.outputs else out_root / source.stem
        if target is not None and produced != target and target.exists() is False:
            try:
                if target.parent != produced.parent:
                    target.parent.mkdir(parents=True, exist_ok=True)
                produced.rename(target)
                produced = target
            except OSError:
                pass
        md_files = list(produced.glob("*.md"))
        if "html" in options["formats"] and md_files:
            md_path = md_files[0]
            try:
                text = md_path.read_text(encoding="utf-8", errors="replace")
                html = render_html(
                    text, title=source.stem, md_dir=produced,
                    inline_images=options.get("inline_images", False),
                    footer=f"由 PDF2MD + marker 转换 · 源文件：{source.name}",
                )
                (produced / f"{source.stem}.html").write_text(html, encoding="utf-8")
            except OSError as exc:
                self.queue.put(("log", f"HTML 生成失败：{exc}"))
        return produced

    # ------------------------------------------------------------- 队列
    def _drain(self) -> None:
        try:
            while True:
                item = self.queue.get_nowait()
                self._handle(item)
        except queue.Empty:
            pass
        self.root.after(80, self._drain)

    def _handle(self, item: tuple) -> None:
        kind = item[0]
        if kind == "engine":
            self._apply_engine(item[1])
        elif kind == "llama":
            self._apply_llama(item[1])
        elif kind == "row":
            _, index, status, elapsed, out = item
            if self.table.exists(str(index)):
                tags = {"完成": ("ok",), "失败": ("fail",), "跳过": ("skip",)}.get(status, ())
                self.table.item(str(index), values=(self.files[index].name, status, elapsed, out),
                                tags=tags)
        elif kind == "progress":
            _, index, desc, n, total = item
            if total:
                self.progress.stop()
                self.progress.configure(mode="determinate", maximum=total, value=n)
                self.status_label.configure(text=f"{desc} {n}/{total}")
        elif kind == "engine_smoke":
            _, ok, note = item
            self._log_append(f"引擎自检：{note}")
            if ok and "偏旧" in note:
                label = self.engine.label if self.engine else "引擎"
                self.engine_label.configure(text=f"引擎：{label}（偏旧）", fg=WARN)
            elif not ok:
                self.engine_label.configure(text="引擎不可用，建议重建", fg=BAD)
        elif kind == "status":
            self.status_label.configure(text=item[1])
        elif kind == "log":
            self._log_append(item[1])
        elif kind == "done":
            _, index, folder, outputs, elapsed = item
            self.outputs[index] = outputs
            label = "、".join(sorted({p.suffix.lstrip(".") for p in outputs})) or "完成"
            if self.table.exists(str(index)):
                self.table.item(str(index),
                                values=(self.files[index].name, "完成",
                                        human_duration(elapsed), label),
                                tags=("ok",))
            self.status_label.configure(text=f"完成：{folder.name}")
        elif kind == "finished":
            _, done, total = item
            self.progress.stop()
            self.progress.configure(mode="determinate", value=100 if done == total else 0)
            self.start_btn.configure(state="normal")
            self.cancel_btn.configure(state="disabled")
            self.status_label.configure(text=f"结束：成功 {done}/{total}")
            self._refresh_start()

    # ------------------------------------------------------------- 日志
    def _log_clear(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _log_append(self, line: str) -> None:
        runlog.write(line)
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
        if int(self.log_text.index("end-1c").split(".")[0]) > 500:
            self.log_text.delete("1.0", "50.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    # ------------------------------------------------------------- 交互
    def _open_row(self, _event=None) -> None:
        selection = self.table.selection()
        if not selection:
            return
        index = int(selection[0])
        outputs = self.outputs.get(index) or []
        if outputs:
            os.startfile(str(outputs[0]))  # type: ignore[attr-defined]
            return
        if 0 <= index < len(self.files):
            os.startfile(str(self.files[index].parent))  # type: ignore[attr-defined]

    def _row_menu(self, event) -> None:
        row = self.table.identify_row(event.y)
        if not row:
            return
        self.table.selection_set(row)
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="打开输出", command=self._open_row)
        menu.add_command(label="打开所在文件夹", command=lambda: self._open_folder(int(row)))
        menu.add_separator()
        menu.add_command(label="从列表移除", command=self.remove_selected)
        menu.tk_popup(event.x_root, event.y_root)

    def _open_folder(self, index: int) -> None:
        outputs = self.outputs.get(index) or []
        target = outputs[0].parent if outputs else (
            self.files[index].parent if 0 <= index < len(self.files) else None)
        if target:
            os.startfile(str(target))  # type: ignore[attr-defined]

    def open_log_dir(self) -> None:
        folder = log_dir()
        try:
            if self.log_path:
                os.startfile(str(folder))  # type: ignore[attr-defined]
        except OSError:
            messagebox.showinfo(APP_NAME, f"日志目录：{folder}")

    def open_output_dir(self) -> None:
        root_dir = self._out_root()
        if root_dir and root_dir.exists():
            os.startfile(str(root_dir))  # type: ignore[attr-defined]
            return
        if self.outputs:
            first = next(iter(self.outputs.values()), None)
            if first:
                os.startfile(str(first[0].parent))  # type: ignore[attr-defined]
                return
        if self.files:
            os.startfile(str(self.files[0].parent))  # type: ignore[attr-defined]

    def _on_close(self) -> None:
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno(APP_NAME, "还有文件在转换，确定退出吗？"):
                return
            self.cancel()
        self._save_state()
        if s := self.settings.get("window"):
            try:
                width, height = s.split("x")
                self.settings["window"] = f"{width}x{height}"
            except ValueError:
                pass
        self.root.destroy()

    def selftest(self) -> int:
        """打包后的自检：界面能建起来就返回 0。"""
        self.root.update_idletasks()
        self.root.update()
        widgets = len(self.root.winfo_children())
        width = self.root.winfo_width()
        height = self.root.winfo_height()
        print(f"selftest: widgets={widgets} size={width}x{height}", flush=True)
        return 0


class EngineDialog:
    """引擎设置：自动准备（uv → Python → marker-pdf）、续装、重建、指定解释器。"""

    def __init__(self, parent: tk.Tk, app: PDF2MDApp) -> None:
        self.app = app
        self.top = tk.Toplevel(parent)
        self.top.title("引擎设置")
        self.top.configure(bg=CARD)
        self.top.geometry("720x700")
        self.top.transient(parent)
        self.top.grab_set()
        self.top.resizable(False, False)
        self._installing = False
        # tkinter 不是线程安全的：后台线程只往队列里塞回调，由主线程轮询执行。
        self._queue: queue.Queue = queue.Queue()

        banner = tk.Frame(self.top, bg=VIVID, padx=20, pady=12)
        banner.pack(fill="x")
        tk.Label(banner, text="⚙ 引擎设置", bg=VIVID, fg="white", anchor="w",
                 font=("Microsoft YaHei UI", 12, "bold")).pack(fill="x")
        tk.Label(banner, text="先准备转换引擎；均衡/精准模式还要单独配置 llama-server。",
                 bg=VIVID, fg="#ffe8d5", anchor="w",
                 font=("Microsoft YaHei UI", 8)).pack(fill="x", pady=(2, 0))

        wrap = tk.Frame(self.top, bg=CARD, padx=20, pady=14)
        wrap.pack(fill="both", expand=True)

        tk.Label(wrap, text="转换引擎不随安装包分发，用的时候再准备。",
                 bg=CARD, fg=TEXT, font=("Microsoft YaHei UI", 10, "bold"), anchor="w").pack(fill="x")
        tk.Label(
            wrap,
            text=("点下面的按钮，程序会自己下载 uv（约 16 MB）、按需装 Python 3.12（约 30 MB），"
                  "再在下面的目录里建独立环境装 marker-pdf（约 500 MB）。\n"
                  "中断了不要紧：下次进来可以接着装，已经下好的部分不会重来。"
                  "识别模型在第一次转换时才下载（快速模式约 110 MB）。"),
            bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 8), anchor="w",
            wraplength=660, justify="left",
        ).pack(fill="x", pady=(4, 12))

        # Python 解释器
        tk.Label(wrap, text="引擎解释器（一般不用手填）", bg=CARD, fg=MUTED,
                 font=("Microsoft YaHei UI", 8, "bold"), anchor="w").pack(fill="x")
        row = tk.Frame(wrap, bg=CARD)
        row.pack(fill="x", pady=(2, 8))
        self.entry = ttk.Entry(row)
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.insert(0, app.settings.get("engine_python", ""))
        ttk.Button(row, text="浏览…", width=7, command=self._browse).pack(side="left", padx=(8, 0))
        ttk.Button(row, text="检测", command=self._probe).pack(side="left", padx=(6, 0))

        # llama-server（均衡/精准模式才需要）
        tk.Label(wrap, text="llama-server（只有均衡/精准模式才用；快速/无 OCR 留空即可）",
                 bg=CARD, fg=LLAMA_FG, font=("Microsoft YaHei UI", 8, "bold"),
                 anchor="w").pack(fill="x", pady=(2, 0))
        llama_row = tk.Frame(wrap, bg=CARD)
        llama_row.pack(fill="x", pady=(2, 2))
        self.llama_entry = ttk.Entry(llama_row)
        self.llama_entry.pack(side="left", fill="x", expand=True)
        self.llama_entry.insert(0, app.settings.get("llama_server", ""))
        ttk.Button(llama_row, text="浏览…", width=7,
                   command=self._browse_llama).pack(side="left", padx=(8, 0))
        ttk.Button(llama_row, text="检测", command=self._probe_llama).pack(side="left", padx=(6, 0))
        llama_btns = tk.Frame(wrap, bg=CARD)
        llama_btns.pack(fill="x", pady=(2, 2))
        self.llama_install_btn = tk.Button(
            llama_btns, text="⬇ 一键安装（llama-server + 模型，约 1.4 GB）",
            command=self._auto_llama, bg=LLAMA_INSTALL, fg="white",
            activebackground=LLAMA_INSTALL_HOVER, activeforeground="white",
            relief="flat", bd=0, cursor="hand2",
            font=("Microsoft YaHei UI", 9, "bold"), padx=12, pady=5,
            highlightthickness=0,
        )
        self.llama_install_btn.pack(side="left")
        ttk.Button(llama_btns, text="去哪下载？", command=self._open_llama_page).pack(
            side="left", padx=(8, 0))
        self.llama_status = tk.Label(wrap, text="", bg=CARD, fg=MUTED, anchor="w",
                                     font=("Microsoft YaHei UI", 8), wraplength=660,
                                     justify="left")
        self.llama_status.pack(fill="x", pady=(0, 8))
        self._refresh_llama_status()

        # 引擎目录
        tk.Label(wrap, text="引擎目录（放 venv，约 0.5 GB）", bg=CARD, fg=MUTED,
                 font=("Microsoft YaHei UI", 8, "bold"), anchor="w").pack(fill="x")
        dir_row = tk.Frame(wrap, bg=CARD)
        dir_row.pack(fill="x", pady=(2, 8))
        self.dir_entry = ttk.Entry(dir_row)
        self.dir_entry.pack(side="left", fill="x", expand=True)
        self.dir_entry.insert(0, str(engine_dir(app.settings)))
        ttk.Button(dir_row, text="浏览…", width=7, command=self._browse_dir).pack(side="left", padx=(8, 0))
        ttk.Button(dir_row, text="打开", width=6, command=self._open_dir).pack(side="left", padx=(6, 0))

        self.status = tk.Label(wrap, text="", bg=CARD, fg=MUTED, anchor="w",
                               font=("Microsoft YaHei UI", 9), wraplength=660, justify="left")
        self.status.pack(fill="x", pady=(6, 4))

        self.progress = ttk.Progressbar(wrap, mode="determinate", maximum=100)
        self.progress.pack(fill="x", pady=(0, 10))

        self.log = tk.Text(wrap, height=9, bg="#0f172a", fg="#cbd5e1", bd=0,
                           font=("Cascadia Mono", 8), padx=10, pady=8, wrap="word")
        self.log.pack(fill="both", expand=True)
        self.log.configure(state="disabled")

        btns = tk.Frame(wrap, bg=CARD)
        btns.pack(fill="x", pady=(12, 0))
        self.install_btn = ttk.Button(btns, text="一键准备引擎（联网约 600 MB）",
                                      command=self._auto_install)
        self.install_btn.pack(side="left")
        self.rebuild_btn = ttk.Button(btns, text="清空重建", command=self._rebuild)
        self.rebuild_btn.pack(side="left", padx=(8, 0))
        self.log_btn = ttk.Button(btns, text="打开日志", command=self._open_logs)
        self.log_btn.pack(side="left", padx=(8, 0))
        self.close_btn = ttk.Button(btns, text="关闭", command=self._close)
        self.close_btn.pack(side="right")
        self.top.protocol("WM_DELETE_WINDOW", self._close)

        self._refresh_resume()
        self.top.after(100, self._poll)

    # ------------------------------------------------------------ 主线程回调
    def _call_soon(self, callback) -> None:
        self._queue.put(callback)

    def _poll(self) -> None:
        """主线程轮询：后台线程要改界面，只能走这里。"""
        try:
            while True:
                callback = self._queue.get_nowait()
                try:
                    callback()
                except tk.TclError:
                    pass
        except queue.Empty:
            pass
        try:
            self.top.after(100, self._poll)
        except tk.TclError:
            pass

    # ------------------------------------------------------------ 状态
    def _target(self) -> Path:
        raw = self.dir_entry.get().strip()
        return Path(raw).expanduser() if raw else data_dir() / "engine"

    def _refresh_resume(self) -> None:
        target = self._target()
        python = target / "Scripts" / "python.exe"
        version = probe_engine(python)
        if version:
            self.status.configure(text=f"这个目录里已经有可用的引擎（{target}）", fg=GOOD)
            self.install_btn.configure(text="重新检查 / 准备")
            return
        try:
            from .bootstrap import read_state

            state = read_state(target) or {}
        except Exception:  # noqa: BLE001
            state = {}
        stage = state.get("stage")
        if stage and stage not in ("done", "error"):
            self.status.configure(
                text=f"上次准备中断在“{stage}”阶段，点按钮可以接着装（不会从头下载）",
                fg=WARN)
            self.install_btn.configure(text="继续准备引擎")
        else:
            self.status.configure(text="还没有准备引擎", fg=MUTED)

    # ------------------------------------------------------------ 日志
    def _log(self, text: str) -> None:
        if threading.current_thread() is threading.main_thread():
            self._append(text)
        else:
            self._call_soon(lambda: self._append(text))

    def _append(self, text: str) -> None:
        try:
            self.log.configure(state="normal")
            self.log.insert("end", text.rstrip() + "\n")
            self.log.see("end")
            self.log.configure(state="disabled")
        except tk.TclError:
            pass

    def _on_progress(self, stage: str, pct: int, total: int) -> None:
        def update() -> None:
            try:
                if total:
                    self.progress.configure(mode="determinate", maximum=100, value=pct)
                    self.status.configure(text=f"{stage} {pct}%", fg=MUTED)
                else:
                    self.progress.configure(mode="indeterminate")
                    if str(self.progress.cget("mode")) != "indeterminate":
                        self.progress.start(12)
                    self.status.configure(text=stage, fg=MUTED)
            except tk.TclError:
                pass

        if threading.current_thread() is threading.main_thread():
            update()
        else:
            self._call_soon(update)

    # ------------------------------------------------------------ 交互
    def _browse(self) -> None:
        path = filedialog.askopenfilename(title="选择引擎的 python.exe",
                                          filetypes=[("Python", "python.exe"), ("所有文件", "*.*")])
        if path:
            self.entry.delete(0, "end")
            self.entry.insert(0, path)

    def _browse_dir(self) -> None:
        folder = filedialog.askdirectory(title="选择引擎目录",
                                         initialdir=str(self._target().parent))
        if folder:
            self.dir_entry.delete(0, "end")
            self.dir_entry.insert(0, folder)
            self._refresh_resume()

    def _open_dir(self) -> None:
        target = self._target()
        try:
            target.mkdir(parents=True, exist_ok=True)
            os.startfile(str(target))  # type: ignore[attr-defined]
        except OSError as exc:
            messagebox.showinfo(APP_NAME, f"打不开目录：{exc}")

    def _open_logs(self) -> None:
        try:
            os.startfile(str(log_dir()))  # type: ignore[attr-defined]
        except OSError:
            messagebox.showinfo(APP_NAME, f"日志目录：{log_dir()}")

    def _probe(self) -> None:
        python = self.entry.get().strip()
        if not python:
            self.status.configure(text="先填一个 python.exe 路径", fg=BAD)
            return
        self.status.configure(text="检测中…", fg=MUTED)

        def work() -> None:
            ok = probe_engine(python)
            self._call_soon(lambda: self._probe_done(ok, python))

        threading.Thread(target=work, daemon=True).start()

    def _probe_done(self, ok: bool, python: str) -> None:
        if ok:
            self.status.configure(text="可用：这个解释器里有 marker", fg=GOOD)
            self.app.settings["engine_python"] = python
            self.app.settings["engine_dir"] = str(Path(python).parent.parent)
            save_settings(self.app.settings)
            self.app.engine = Engine(python=Path(python), source="设置里指定")
            self.app._apply_engine(self.app.engine)
        else:
            self.status.configure(text="不可用：这个解释器里没有 marker，或启动失败", fg=BAD)

    # ------------------------------------------------------------ llama-server
    def _refresh_llama_status(self) -> None:
        raw = self.llama_entry.get().strip()
        found = resolve_llama_path(raw) if raw else find_llama_server()
        if found:
            self.llama_status.configure(text=f"已找到：{found}", fg=GOOD)
        else:
            self.llama_status.configure(
                text=("未找到。点上面的“一键安装”自动装 llama-server 和模型（约 1.4 GB）；"
                      "均衡/精准模式会失败，只差这个的话可以先用“快速”模式。"
                      "也可以手动下载：https://github.com/ggml-org/llama.cpp/releases"
                      "（填 llama-server.exe 路径或它所在目录）"),
                fg=LLAMA_FG)

    def _browse_llama(self) -> None:
        path = filedialog.askopenfilename(
            title="选择 llama-server.exe",
            filetypes=[("llama-server", "llama-server.exe"), ("所有文件", "*.*")])
        if path:
            self.llama_entry.delete(0, "end")
            self.llama_entry.insert(0, path)
            self._save_llama(path)

    def _probe_llama(self) -> None:
        raw = self.llama_entry.get().strip()
        found = resolve_llama_path(raw) if raw else find_llama_server()
        self._refresh_llama_status()
        if found:
            if not raw:
                # 没手填，是环境变量/PATH 找到的；把它记下来，下次打开界面更直观
                self.llama_entry.delete(0, "end")
                self.llama_entry.insert(0, str(found))
            self._save_llama(str(found))
            self._log(f"llama-server 可用：{found}")
        else:
            self._log("没有找到 llama-server（快速/无 OCR 模式不受影响）")

    def _save_llama(self, value: str) -> None:
        self.app.settings["llama_server"] = value
        save_settings(self.app.settings)
        self._refresh_llama_status()

    def _open_llama_page(self) -> None:
        try:
            webbrowser.open(LLAMA_URL)
        except Exception:  # noqa: BLE001 - 打不开浏览器就退化成提示
            messagebox.showinfo(APP_NAME, LLAMA_URL)

    def _auto_llama(self) -> None:
        """一键装 llama-server：查 release → 下载 → 解压 → 试跑。"""
        if self._installing:
            return
        self._installing = True
        self.llama_install_btn.configure(state="disabled")
        self.install_btn.configure(state="disabled")
        self.rebuild_btn.configure(state="disabled")
        self.progress.configure(mode="determinate", maximum=100, value=0)
        self.status.configure(text="正在安装 llama-server…", fg=MUTED)
        self._log("开始安装 llama-server（Windows CPU 版）")

        def work() -> None:
            exe: Path | None = None
            models_ok = False
            try:
                exe, models_ok = install_balanced_stack(
                    None, None, self._log, self._on_progress)
            except Exception as exc:  # noqa: BLE001 - 界面不能被下载异常带走
                self._log(f"安装异常：{type(exc).__name__}: {exc}")
            self._call_soon(lambda: self._llama_done(exe, models_ok))

        threading.Thread(target=work, daemon=True).start()

    def _llama_done(self, exe: Path | None, models_ok: bool = True) -> None:
        self._installing = False
        try:
            self.progress.stop()
            self.progress.configure(mode="determinate", value=100 if exe else 0)
            self.llama_install_btn.configure(state="normal")
            self.install_btn.configure(state="normal")
            self.rebuild_btn.configure(state="normal")
        except tk.TclError:
            return
        if exe is None:
            self.status.configure(text="llama-server 安装失败（详情见日志）；可以继续用快速模式", fg=BAD)
            return
        self.llama_entry.delete(0, "end")
        self.llama_entry.insert(0, str(exe))
        self._save_llama(str(exe))
        self.app.llama_server = exe
        if models_ok:
            self.status.configure(text=f"llama-server + 模型已就绪：{exe}", fg=GOOD)
        else:
            self.status.configure(
                text="llama-server 装好了，但模型没下完（详情见日志）；可重试或先用快速模式",
                fg=WARN)
        self.app._after_engine_dialog()


    def _start(self, fresh: bool) -> None:
        if self._installing:
            return
        self._installing = True
        self.install_btn.configure(state="disabled")
        self.rebuild_btn.configure(state="disabled")
        self.llama_install_btn.configure(state="disabled")
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)
        self.status.configure(text="正在准备：uv → Python → marker-pdf…", fg=MUTED)
        target = self._target()
        self._log(f"目标目录：{target}")

        def work() -> None:
            ok = False
            try:
                ok = install_engine(target, self._log, self._on_progress, fresh=fresh)
            except Exception as exc:  # noqa: BLE001
                self._log(f"安装异常：{type(exc).__name__}: {exc}")
            self._call_soon(lambda: self._install_done(ok, target))

        threading.Thread(target=work, daemon=True).start()

    def _auto_install(self) -> None:
        self._start(fresh=False)

    def _rebuild(self) -> None:
        if not messagebox.askyesno(
                APP_NAME,
                "清空现有引擎目录后重装？\n\n已经下载的 uv、Python 不会重下，"
                "但这个目录里的 marker 环境和依赖会删掉重装（约 500 MB）。"):
            return
        self._start(fresh=True)

    def _install_done(self, ok: bool, target: Path) -> None:
        self._installing = False
        try:
            self.progress.stop()
            self.progress.configure(mode="determinate", value=100 if ok else 0)
            self.install_btn.configure(state="normal")
            self.rebuild_btn.configure(state="normal")
            self.llama_install_btn.configure(state="normal")
        except tk.TclError:
            return
        python = target / "Scripts" / "python.exe"
        if ok and probe_engine(python):
            self.app.settings["engine_dir"] = str(target)
            self.status.configure(text="引擎准备完成（识别模型将在第一次转换时下载）", fg=GOOD)
            self.entry.delete(0, "end")
            self.entry.insert(0, str(python))
            self._probe_done(True, str(python))
        else:
            self.status.configure(text="准备失败，详情见日志；可以换网络后点“继续准备”", fg=BAD)
            self._refresh_resume()

    def _close(self) -> None:
        if self._installing and not messagebox.askyesno(
                APP_NAME, "引擎还在准备中，现在关闭会中断下载（下次可以接着装）。确定关闭？"):
            return
        self.app.settings["engine_dir"] = str(self._target())
        self.app.settings["llama_server"] = self.llama_entry.get().strip()
        save_settings(self.app.settings)
        self.app.llama_server = find_llama_server(self.app.settings["llama_server"])
        try:
            self.top.destroy()
        finally:
            self.app._after_engine_dialog()

    def auto_start(self) -> None:
        self.top.after(300, self._auto_install)


def run() -> int:
    root = tk.Tk()
    app = PDF2MDApp(root)
    root.mainloop()
    return 0


def selftest() -> int:
    root = tk.Tk()
    app = PDF2MDApp(root)
    code = app.selftest()
    root.destroy()
    return code
