"""Settings window: connection, panel toggles, wallpaper, Rainmeter, themes. Everything applies live."""
from __future__ import annotations

import queue
import sys
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk
from typing import Any, Callable

from PIL import Image, ImageTk

from . import APP_NAME, __version__
from .config import Config, PANEL_KEYS
from .engine import Engine
from . import winutil
from .sensors import is_admin
from .themes import all_themes, get_theme, save_user_theme

BG = "#14161c"
PANEL = "#1c1f27"
FG = "#e8eaf0"
MUTED = "#8b93a7"
ACCENT = "#00c8e6"

PANEL_LABELS = {
    "clock": "Clock", "date": "Date", "cpu": "CPU usage", "gpu": "GPU usage", "ram": "RAM",
    "disk": "Disk usage", "net": "Network speed", "temps": "Temperatures + fan",
    "uptime": "Uptime", "battery": "Battery",
}


def _hex(c) -> str:
    return c if isinstance(c, str) else "#%02x%02x%02x" % tuple(c[:3])


class App:
    def __init__(self, root: tk.Tk, cfg: Config, engine: Engine, start_minimized: bool = False,
                 tray_factory=None, instance=None, icon_image=None) -> None:
        self.root = root
        self.cfg = cfg
        self.engine = engine
        self._save_job = None
        self._preview_img = None
        self.vars: dict[str, tk.Variable] = {}
        self.commands: queue.Queue = queue.Queue()
        self.tray = None
        self.instance = instance
        self._startup_cache = False
        self._tray_hinted = False
        self._quitting = False

        root.title(f"{APP_NAME} {__version__}")
        root.configure(bg=BG)
        root.minsize(760, 560)
        self._style()

        outer = ttk.Frame(root, padding=10)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(1, weight=1)
        outer.rowconfigure(0, weight=1)

        left = ttk.Frame(outer)
        left.grid(row=0, column=0, sticky="n", padx=(0, 12))
        self.preview = tk.Label(left, bg="#000", width=480, height=320, bd=0)
        self.preview.pack()
        self.status = ttk.Label(left, text="Starting...", wraplength=470, foreground=MUTED)
        self.status.pack(anchor="w", pady=(6, 0))
        self.page_label = ttk.Label(left, text="", foreground=MUTED)
        self.page_label.pack(anchor="w")
        row = ttk.Frame(left)
        row.pack(anchor="w", pady=6)
        ttk.Label(row, text="Show now:").pack(side="left")
        for text, page in (("Auto", None), ("Dashboard", "panels"), ("Rainmeter", "rm_skin"), ("Wallpaper", "wallpaper")):
            ttk.Button(row, text=text, width=10, command=lambda p=page: self.engine.show_page(p)).pack(side="left", padx=2)

        nb = ttk.Notebook(outer)
        nb.grid(row=0, column=1, sticky="nsew")
        self.tab_screen = ttk.Frame(nb, padding=12)
        self.tab_panels = ttk.Frame(nb, padding=12)
        self.tab_wall = ttk.Frame(nb, padding=12)
        self.tab_rm = ttk.Frame(nb, padding=12)
        self.tab_theme = ttk.Frame(nb, padding=12)
        self.tab_sys = ttk.Frame(nb, padding=12)
        for tab, name in ((self.tab_screen, "Screen"), (self.tab_panels, "Panels"), (self.tab_wall, "Wallpaper"),
                          (self.tab_rm, "Rainmeter"), (self.tab_theme, "Themes"), (self.tab_sys, "System")):
            nb.add(tab, text=name)

        self._build_screen()
        self._build_panels()
        self._build_wall()
        self._build_rm()
        self._build_theme()
        self._build_sys()

        self._set_icon(icon_image)
        self._startup_cache = winutil.startup_state() is not None
        self.startup_var.set(self._startup_cache)
        if tray_factory is not None:
            tray = tray_factory(self.post_command, self.tray_state)
            if tray.start():
                self.tray = tray
        root.protocol("WM_DELETE_WINDOW", self.on_close_button)
        if start_minimized:
            if self.tray is not None:
                root.withdraw()
            else:
                root.iconify()
        if self.instance is not None:
            self.instance.listen(lambda: self.post_command(("open",)))
        self._poll_commands()
        self._tick()

    # ------------------------------------------------------------------ plumbing
    def _style(self) -> None:
        st = ttk.Style(self.root)
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        st.configure(".", background=BG, foreground=FG, fieldbackground=PANEL, bordercolor="#2a2e39",
                     lightcolor=BG, darkcolor=BG, troughcolor=PANEL, font=("Segoe UI", 10))
        st.configure("TFrame", background=BG)
        st.configure("TLabel", background=BG, foreground=FG)
        st.configure("TCheckbutton", background=BG, foreground=FG)
        st.configure("TRadiobutton", background=BG, foreground=FG)
        st.configure("TButton", background=PANEL, foreground=FG, padding=5)
        st.map("TButton", background=[("active", "#2a2e39")])
        st.configure("TNotebook", background=BG, borderwidth=0)
        st.configure("TNotebook.Tab", background=PANEL, foreground=MUTED, padding=(12, 6))
        st.map("TNotebook.Tab", background=[("selected", BG)], foreground=[("selected", ACCENT)])
        st.configure("Horizontal.TScale", background=BG)
        st.configure("TEntry", insertcolor=FG)
        st.configure("TCombobox", arrowcolor=FG)

    def _save_soon(self) -> None:
        if self._save_job is not None:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(400, self._save_now)

    def _save_now(self) -> None:
        self._save_job = None
        self.cfg.save()

    def bound(self, kind: str, path: tuple, default: Any = None, after: Callable[[], None] | None = None):
        """Create a tk variable tied to cfg[path...]; changes apply live and are saved."""
        node = self.cfg.data
        for key in path[:-1]:
            node = node[key]
        current = node.get(path[-1], default)
        var: tk.Variable
        if kind == "bool":
            var = tk.BooleanVar(value=bool(current))
        elif kind == "int":
            var = tk.IntVar(value=int(current))
        elif kind == "float":
            var = tk.DoubleVar(value=float(current))
        else:
            var = tk.StringVar(value=str(current))

        def write(*_):
            try:
                value = var.get()
            except tk.TclError:
                return
            target = self.cfg.data
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            self._save_soon()
            if after:
                after()

        var.trace_add("write", write)
        return var

    def _row(self, parent, label: str, widget_factory, row: int, hint: str = "") -> ttk.Frame:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=4, padx=(0, 10))
        widget = widget_factory(parent)
        widget.grid(row=row, column=1, sticky="we", pady=4)
        if hint:
            ttk.Label(parent, text=hint, foreground=MUTED).grid(row=row, column=2, sticky="w", padx=8)
        return widget

    # ------------------------------------------------------------------ Screen tab
    def _build_screen(self) -> None:
        t = self.tab_screen
        t.columnconfigure(1, weight=1)
        from turzx_protocol import discover_ports
        self.port_var = tk.StringVar(value=self.cfg["port"])
        ports = [p.device for p in discover_ports()]
        self.port_combo = ttk.Combobox(t, textvariable=self.port_var, values=ports, width=14)
        self._row(t, "COM port", lambda p: self.port_combo, 0, "Leave empty for auto-detect")
        btns = ttk.Frame(t)
        btns.grid(row=1, column=1, sticky="w", pady=4)
        ttk.Button(btns, text="Connect", command=self._connect).pack(side="left")
        ttk.Button(btns, text="Disconnect", command=self.engine.request_disconnect).pack(side="left", padx=6)
        ttk.Button(btns, text="Rescan ports", command=self._rescan).pack(side="left")

        orient = self.bound("int", ("orientation",), 2, after=self.engine.apply_display_settings)
        of = ttk.Frame(t)
        for text, val in (("Landscape 480x320", 2), ("Landscape (flipped)", 3), ("Portrait 320x480", 0), ("Portrait (flipped)", 1)):
            ttk.Radiobutton(of, text=text, variable=orient, value=val).pack(anchor="w")
        self._row(t, "Orientation", lambda p: of, 2)

        bright = self.bound("int", ("brightness",), 80, after=self._brightness_soon)
        self._row(t, "Brightness", lambda p: ttk.Scale(p, from_=5, to=100, variable=bright, orient="horizontal"), 3)

        mode = self.mode_var = self.bound("str", ("mode",), "cycle")
        mf = ttk.Frame(t)
        for text, val in (("Cycle through pages", "cycle"), ("Dashboard only", "panels"),
                          ("Split: dashboard on one half, Rainmeter on the other", "split"),
                          ("Rainmeter only", "rainmeter"), ("Wallpaper only", "wallpaper")):
            ttk.Radiobutton(mf, text=text, variable=mode, value=val).pack(anchor="w")
        self._row(t, "Show", lambda p: mf, 4)

        cyc = self.bound("int", ("cycle_seconds",), 8)
        self._row(t, "Seconds per page", lambda p: ttk.Spinbox(p, from_=2, to=120, textvariable=cyc, width=6), 5)

        pages_frame = ttk.Frame(t)
        self.page_vars: dict[str, tk.BooleanVar] = {}
        chosen = set(self.cfg["cycle_pages"])
        for key, label in (("panels", "Dashboard"), ("rainmeter", "Rainmeter skins"), ("split", "Split (dashboard + Rainmeter)"),
                           ("wallpaper", "Wallpaper (+clock)")):
            v = tk.BooleanVar(value=key in chosen)
            v.trace_add("write", lambda *_: self._pages_changed())
            self.page_vars[key] = v
            ttk.Checkbutton(pages_frame, text=label, variable=v).pack(anchor="w")
        self._row(t, "Pages in the cycle", lambda p: pages_frame, 6)

        interval = self.bound("float", ("interval",), 1.0)
        self._row(t, "Update every (s)", lambda p: ttk.Spinbox(p, from_=0.2, to=10, increment=0.2, textvariable=interval, width=6), 7,
                  "Faster = more USB traffic")

    def _pages_changed(self) -> None:
        self.cfg["cycle_pages"] = [k for k, v in self.page_vars.items() if v.get()]
        self._save_soon()

    def _brightness_soon(self) -> None:
        if getattr(self, "_bright_job", None):
            self.root.after_cancel(self._bright_job)
        self._bright_job = self.root.after(300, self.engine.apply_display_settings)

    def _connect(self) -> None:
        port = self.port_var.get().strip() or None
        self.engine.request_connect(port)

    def _rescan(self) -> None:
        from turzx_protocol import auto_detect_port, discover_ports
        self.port_combo["values"] = [p.device for p in discover_ports()]
        guess = auto_detect_port()
        if guess:
            self.port_var.set(guess)

    # ------------------------------------------------------------------ Panels tab
    def _build_panels(self) -> None:
        t = self.tab_panels
        ttk.Label(t, text="Toggle what appears on the dashboard page:", foreground=MUTED).grid(row=0, column=0, columnspan=2, sticky="w")
        for i, key in enumerate(PANEL_KEYS):
            var = self.bound("bool", ("panels", key), False)
            ttk.Checkbutton(t, text=PANEL_LABELS.get(key, key), variable=var).grid(row=1 + i // 2, column=i % 2, sticky="w", padx=6, pady=3)
        base = 2 + len(PANEL_KEYS) // 2
        ttk.Separator(t).grid(row=base, column=0, columnspan=2, sticky="we", pady=10)
        h24 = self.bound("bool", ("clock", "hour24"), True)
        secs = self.bound("bool", ("clock", "seconds"), False)
        ttk.Checkbutton(t, text="24-hour clock", variable=h24).grid(row=base + 1, column=0, sticky="w", padx=6)
        ttk.Checkbutton(t, text="Show seconds", variable=secs).grid(row=base + 1, column=1, sticky="w", padx=6)
        fmt = self.bound("str", ("clock", "date_format"), "%A, %d %B %Y")
        ttk.Label(t, text="Date format").grid(row=base + 2, column=0, sticky="w", padx=6, pady=(8, 0))
        ttk.Entry(t, textvariable=fmt, width=28).grid(row=base + 2, column=1, sticky="w", pady=(8, 0))
        ttk.Label(t, text="e.g. %a %d/%m  ->  Tue 03/11", foreground=MUTED).grid(row=base + 3, column=1, sticky="w")
        drive = self.bound("str", ("disk_drive",), "C:\\")
        ttk.Label(t, text="Disk to monitor").grid(row=base + 4, column=0, sticky="w", padx=6, pady=(8, 0))
        ttk.Entry(t, textvariable=drive, width=10).grid(row=base + 4, column=1, sticky="w", pady=(8, 0))

        ttk.Separator(t).grid(row=base + 5, column=0, columnspan=2, sticky="we", pady=10)
        ttk.Label(t, text="Split mode - dashboard half shows:", foreground=MUTED).grid(row=base + 6, column=0, columnspan=2, sticky="w")
        for i, key in enumerate(PANEL_KEYS):
            var = self.bound("bool", ("split", "panels", key), False)
            ttk.Checkbutton(t, text=PANEL_LABELS.get(key, key), variable=var).grid(
                row=base + 7 + i // 2, column=i % 2, sticky="w", padx=6, pady=2)
        r = base + 7 + (len(PANEL_KEYS) + 1) // 2
        ratio = self.bound("float", ("split", "ratio"), 0.5)
        ttk.Label(t, text="Dashboard share").grid(row=r, column=0, sticky="w", padx=6, pady=(8, 0))
        ttk.Scale(t, from_=0.25, to=0.75, variable=ratio, orient="horizontal").grid(row=r, column=1, sticky="we", pady=(8, 0))
        first = self.bound("bool", ("split", "dashboard_first"), True)
        ttk.Checkbutton(t, text="Dashboard on the left / top", variable=first).grid(row=r + 1, column=1, sticky="w")

    # ------------------------------------------------------------------ Wallpaper tab
    def _build_wall(self) -> None:
        t = self.tab_wall
        t.columnconfigure(1, weight=1)
        self.wall_info = ttk.Label(t, text="Detecting...", wraplength=420, foreground=MUTED, justify="left")
        self.wall_info.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
        src = self.bound("str", ("wallpaper", "source"), "auto", after=self.engine.refresh_wallpaper)
        sf = ttk.Frame(t)
        for text, val in (("Follow automatically (Wallpaper Engine, else Windows)", "auto"),
                          ("Wallpaper Engine only", "wallpaper_engine"), ("Windows wallpaper only", "windows"),
                          ("Screen capture (exact look of scene/web wallpapers)", "screen"),
                          ("A file I choose", "custom")):
            ttk.Radiobutton(sf, text=text, variable=src, value=val).pack(anchor="w")
        self._row(t, "Source", lambda p: sf, 1)
        custom = self.bound("str", ("wallpaper", "custom_path"), "", after=self.engine.refresh_wallpaper)
        cf = ttk.Frame(t)
        ttk.Entry(cf, textvariable=custom, width=34).pack(side="left", fill="x", expand=True)
        ttk.Button(cf, text="Browse", command=lambda: self._browse_file(custom)).pack(side="left", padx=4)
        self._row(t, "Custom file", lambda p: cf, 2)
        fit = self.bound("str", ("wallpaper", "fit"), "cover")
        self._row(t, "Fit", lambda p: ttk.Combobox(p, textvariable=fit, values=["cover", "contain", "stretch"], state="readonly", width=12), 3)
        dim = self.bound("float", ("wallpaper", "dim"), 0.3)
        self._row(t, "Darken", lambda p: ttk.Scale(p, from_=0, to=0.9, variable=dim, orient="horizontal"), 4, "helps text readability")
        blur = self.bound("float", ("wallpaper", "blur"), 0.0)
        self._row(t, "Blur", lambda p: ttk.Scale(p, from_=0, to=12, variable=blur, orient="horizontal"), 5)
        pos = self.bound("float", ("wallpaper", "video_position"), 0.15, after=self.engine.refresh_wallpaper)
        self._row(t, "Video still at", lambda p: ttk.Scale(p, from_=0, to=0.95, variable=pos, orient="horizontal"), 6,
                  "which moment of a video wallpaper")
        mon = self.bound("int", ("wallpaper", "monitor"), 0, after=self.engine.refresh_wallpaper)
        self._row(t, "Monitor #", lambda p: ttk.Spinbox(p, from_=0, to=8, textvariable=mon, width=5), 7)
        ttk.Button(t, text="Re-detect now", command=self.engine.refresh_wallpaper).grid(row=8, column=1, sticky="w", pady=10)

    def _browse_file(self, var: tk.StringVar) -> None:
        path = filedialog.askopenfilename(title="Choose an image or video",
                                          filetypes=[("Images / video", "*.png *.jpg *.jpeg *.bmp *.webp *.gif *.mp4 *.webm *.mkv *.avi *.mov"),
                                                     ("All files", "*.*")])
        if path:
            var.set(path)

    # ------------------------------------------------------------------ Rainmeter tab
    def _build_rm(self) -> None:
        t = self.tab_rm
        t.columnconfigure(1, weight=1)
        self.rm_info = ttk.Label(t, text="", wraplength=420, foreground=MUTED, justify="left")
        self.rm_info.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))
        s = self.bound("str", ("rainmeter", "settings_path"), "")
        k = self.bound("str", ("rainmeter", "skins_path"), "")
        sf = ttk.Frame(t)
        ttk.Entry(sf, textvariable=s, width=32).pack(side="left", fill="x", expand=True)
        ttk.Button(sf, text="Browse", command=lambda: self._browse_any(s, True)).pack(side="left", padx=4)
        self._row(t, "Rainmeter.ini", lambda p: sf, 1, "empty = auto")
        kf = ttk.Frame(t)
        ttk.Entry(kf, textvariable=k, width=32).pack(side="left", fill="x", expand=True)
        ttk.Button(kf, text="Browse", command=lambda: self._browse_any(k, False)).pack(side="left", padx=4)
        self._row(t, "Skins folder", lambda p: kf, 2, "empty = auto")
        layout = self.bound("str", ("rainmeter", "layout"), "fit")
        lf = ttk.Frame(t)
        ttk.Radiobutton(lf, text="One skin per page, scaled up to be readable", variable=layout, value="fit").pack(anchor="w")
        ttk.Radiobutton(lf, text="Mini copy of my whole desktop layout", variable=layout, value="desktop").pack(anchor="w")
        self._row(t, "Layout", lambda p: lf, 3)
        scale = self.bound("float", ("rainmeter", "scale"), 1.0)
        self._row(t, "Zoom", lambda p: ttk.Scale(p, from_=0.5, to=1.5, variable=scale, orient="horizontal"), 4)
        showwp = self.bound("bool", ("rainmeter", "show_wallpaper"), True)
        ttk.Checkbutton(t, text="Draw skins over the wallpaper", variable=showwp).grid(row=5, column=1, sticky="w")

        ttk.Label(t, text="Your loaded skins (tick to show):").grid(row=6, column=0, columnspan=2, sticky="w", pady=(10, 2))
        self.skin_frame = ttk.Frame(t)
        self.skin_frame.grid(row=7, column=0, columnspan=3, sticky="we")
        self._skin_vars: dict[str, tk.BooleanVar] = {}
        bf = ttk.Frame(t)
        bf.grid(row=8, column=0, columnspan=3, sticky="w", pady=6)
        ttk.Button(bf, text="Rescan skins", command=self._rescan_skins).pack(side="left")
        ttk.Label(t, text="Skipped / guessed items:").grid(row=9, column=0, columnspan=2, sticky="w")
        self.unsup = tk.Text(t, height=5, width=52, bg=PANEL, fg=MUTED, relief="flat", wrap="word")
        self.unsup.grid(row=10, column=0, columnspan=3, sticky="we")
        ttk.Label(t, text="Plugin measure overrides (one per line, e.g. MeasureGPUTemp=gpu_temp):",
                  foreground=MUTED).grid(row=11, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self.overrides = tk.Text(t, height=3, width=52, bg=PANEL, fg=FG, relief="flat", insertbackground=FG)
        self.overrides.grid(row=12, column=0, columnspan=3, sticky="we")
        self.overrides.insert("1.0", "\n".join(f"{a}={b}" for a, b in self.cfg["rainmeter"]["measure_overrides"].items()))
        self.overrides.bind("<FocusOut>", lambda e: self._save_overrides())
        ttk.Label(t, text="sensor keys: cpu cpu_temp cpu_clock gpu gpu_temp gpu_mem gpu_clock gpu_power ram disk net_down net_up fan battery",
                  foreground=MUTED, wraplength=440).grid(row=13, column=0, columnspan=3, sticky="w")

    def _browse_any(self, var: tk.StringVar, file: bool) -> None:
        path = filedialog.askopenfilename(title="Rainmeter.ini", filetypes=[("ini", "*.ini")]) if file \
            else filedialog.askdirectory(title="Rainmeter Skins folder")
        if path:
            var.set(path)

    def _save_overrides(self) -> None:
        data = {}
        for line in self.overrides.get("1.0", "end").splitlines():
            if "=" in line:
                a, _, b = line.partition("=")
                if a.strip() and b.strip():
                    data[a.strip()] = b.strip()
        self.cfg["rainmeter"]["measure_overrides"] = data
        self._save_soon()

    def _rescan_skins(self) -> None:
        self.engine.rm.refresh(self.cfg["rainmeter"], self.engine._screen_size(), force=True)
        self._refresh_skin_list()

    def _refresh_skin_list(self) -> None:
        active = self.engine.rm.active
        labels = [a.label for a in active]
        if labels == list(self._skin_vars.keys()):
            return
        for child in self.skin_frame.winfo_children():
            child.destroy()
        self._skin_vars = {}
        disabled = {d.lower() for d in self.cfg["rainmeter"]["disabled_skins"]}
        for a in active:
            v = tk.BooleanVar(value=a.label.lower() not in disabled)
            v.trace_add("write", lambda *_: self._skins_changed())
            self._skin_vars[a.label] = v
            ttk.Checkbutton(self.skin_frame, text=a.label, variable=v).pack(anchor="w")
        if not active:
            ttk.Label(self.skin_frame, text="(none found)", foreground=MUTED).pack(anchor="w")

    def _skins_changed(self) -> None:
        self.cfg["rainmeter"]["disabled_skins"] = [k for k, v in self._skin_vars.items() if not v.get()]
        self._save_soon()

    # ------------------------------------------------------------------ Themes tab
    def _build_theme(self) -> None:
        t = self.tab_theme
        t.columnconfigure(1, weight=1)
        ttk.Label(t, text="Pick a theme:").grid(row=0, column=0, sticky="w")
        self.theme_list = tk.Listbox(t, height=8, bg=PANEL, fg=FG, selectbackground=ACCENT, selectforeground="#000",
                                     relief="flat", exportselection=False)
        self.theme_list.grid(row=1, column=0, rowspan=8, sticky="ns", padx=(0, 12))
        self._reload_themes()
        self.theme_list.bind("<<ListboxSelect>>", self._theme_selected)

        self.ov_vars: dict[str, tk.Variable] = {}
        ov = self.cfg["theme_overrides"]
        base = get_theme(self.cfg["theme"], ov)

        def color_btn(key: str, label: str, row: int) -> None:
            ttk.Label(t, text=label).grid(row=row, column=1, sticky="w")
            btn = tk.Button(t, text="  ", width=6, bg=_hex(base[key]), relief="flat",
                            command=lambda k=key: self._pick_color(k, btn))
            btn.grid(row=row, column=2, sticky="w", pady=2)
            self.ov_vars[key] = btn  # type: ignore[assignment]

        for i, (key, label) in enumerate((("accent", "Accent colour"), ("accent2", "Second accent"), ("text", "Text"),
                                          ("subtext", "Small text"), ("warn", "Warning"))):
            color_btn(key, label, 1 + i)
        ttk.Label(t, text="Gauge style").grid(row=6, column=1, sticky="w")
        self.style_var = tk.StringVar(value=base["style"])
        cb = ttk.Combobox(t, textvariable=self.style_var, values=["ring", "bar", "spark", "text"], state="readonly", width=10)
        cb.grid(row=6, column=2, sticky="w")
        cb.bind("<<ComboboxSelected>>", lambda e: self._set_override("style", self.style_var.get()))
        ttk.Label(t, text="Font").grid(row=7, column=1, sticky="w")
        self.font_var = tk.StringVar(value=base["font"])
        fe = ttk.Entry(t, textvariable=self.font_var, width=16)
        fe.grid(row=7, column=2, sticky="w")
        fe.bind("<FocusOut>", lambda e: self._set_override("font", self.font_var.get()))
        ttk.Label(t, text="Card blur").grid(row=8, column=1, sticky="w")
        self.blur_var = tk.DoubleVar(value=base["glass_blur"])
        sc = ttk.Scale(t, from_=0, to=16, variable=self.blur_var, orient="horizontal",
                       command=lambda v: self._set_override("glass_blur", round(float(v), 1)))
        sc.grid(row=8, column=2, sticky="we")
        ttk.Label(t, text="Card opacity").grid(row=9, column=1, sticky="w")
        self.opacity_var = tk.DoubleVar(value=base["card"][3])
        sc2 = ttk.Scale(t, from_=0, to=255, variable=self.opacity_var, orient="horizontal", command=self._opacity_changed)
        sc2.grid(row=9, column=2, sticky="we")

        bar = ttk.Frame(t)
        bar.grid(row=10, column=0, columnspan=3, sticky="w", pady=(12, 0))
        self.new_name = tk.StringVar(value="My theme")
        ttk.Entry(bar, textvariable=self.new_name, width=18).pack(side="left")
        ttk.Button(bar, text="Save as new theme", command=self._save_theme).pack(side="left", padx=6)
        ttk.Button(bar, text="Reset tweaks", command=self._reset_overrides).pack(side="left")
        ttk.Label(t, text="Themes are JSON files in %APPDATA%\\TurzxDash\\themes - share them or edit by hand.",
                  foreground=MUTED, wraplength=440).grid(row=11, column=0, columnspan=3, sticky="w", pady=6)

    def _reload_themes(self) -> None:
        self.theme_list.delete(0, "end")
        names = list(all_themes().keys())
        for n in names:
            self.theme_list.insert("end", n)
        if self.cfg["theme"] in names:
            idx = names.index(self.cfg["theme"])
            self.theme_list.selection_set(idx)
            self.theme_list.see(idx)

    def _theme_selected(self, _event=None) -> None:
        sel = self.theme_list.curselection()
        if not sel:
            return
        self.cfg["theme"] = self.theme_list.get(sel[0])
        self.cfg["theme_overrides"] = {}
        self._sync_theme_widgets()
        self._save_soon()

    def _sync_theme_widgets(self) -> None:
        base = get_theme(self.cfg["theme"], self.cfg["theme_overrides"])
        for key, btn in self.ov_vars.items():
            btn.configure(bg=_hex(base[key]))  # type: ignore[attr-defined]
        self.style_var.set(base["style"])
        self.font_var.set(base["font"])
        self.blur_var.set(base["glass_blur"])
        self.opacity_var.set(base["card"][3])

    def _set_override(self, key: str, value: Any) -> None:
        self.cfg["theme_overrides"][key] = value
        self._save_soon()

    def _opacity_changed(self, value: str) -> None:
        base = get_theme(self.cfg["theme"], self.cfg["theme_overrides"])
        card = list(base["card"])
        card[3] = int(float(value))
        self._set_override("card", card)

    def _pick_color(self, key: str, btn: tk.Button) -> None:
        current = _hex(get_theme(self.cfg["theme"], self.cfg["theme_overrides"])[key])
        _rgb, chosen = colorchooser.askcolor(color=current, title=f"Pick {key}")
        if chosen:
            btn.configure(bg=chosen)
            self._set_override(key, chosen)

    def _save_theme(self) -> None:
        name = self.new_name.get().strip() or "My theme"
        theme = get_theme(self.cfg["theme"], self.cfg["theme_overrides"])
        theme["name"] = name
        save_user_theme(theme)
        self.cfg["theme"] = name
        self.cfg["theme_overrides"] = {}
        self._reload_themes()
        self._save_soon()

    def _reset_overrides(self) -> None:
        self.cfg["theme_overrides"] = {}
        self._sync_theme_widgets()
        self._save_soon()

    # ------------------------------------------------------------------ System tab
    def _build_sys(self) -> None:
        t = self.tab_sys
        auto = self.bound("bool", ("auto_connect",), True)
        ttk.Checkbutton(t, text="Connect to the screen automatically", variable=auto).pack(anchor="w", pady=2)
        tray_close = self.bound("bool", ("close_to_tray",), True)
        ttk.Checkbutton(t, text="Closing the window keeps TurzxDash running in the system tray", variable=tray_close).pack(anchor="w", pady=2)
        mini = self.bound("bool", ("start_minimized",), False)
        ttk.Checkbutton(t, text="Start hidden in the tray", variable=mini).pack(anchor="w", pady=2)
        self.startup_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(t, text="Start with Windows", variable=self.startup_var, command=self._toggle_startup).pack(anchor="w", pady=2)
        self.admin_var = tk.BooleanVar(value=bool(self.cfg["run_as_admin"]) or is_admin())
        ttk.Checkbutton(t, text="Run as administrator (needed for CPU temperature + fan speed)", variable=self.admin_var,
                        command=self._toggle_admin).pack(anchor="w", pady=2)
        ttk.Label(t, text="Close the official UsbMonitor.exe first - only one program can use the screen.",
                  foreground=MUTED, wraplength=440).pack(anchor="w", pady=(6, 2))
        ttk.Label(t, text="Sensors (why a value shows --):").pack(anchor="w", pady=(6, 0))
        self.diag_box = tk.Text(t, height=8, bg=PANEL, fg=MUTED, relief="flat", wrap="word")
        self.diag_box.pack(fill="x")
        ttk.Label(t, text="Log:").pack(anchor="w", pady=(6, 0))
        self.log_box = tk.Text(t, height=6, bg=PANEL, fg=MUTED, relief="flat", wrap="word")
        self.log_box.pack(fill="both", expand=True)
        row = ttk.Frame(t)
        row.pack(anchor="w", pady=6)
        ttk.Button(row, text="Open log folder", command=self._open_logs).pack(side="left")
        ttk.Button(row, text="Quit TurzxDash", command=self.close).pack(side="left", padx=8)

    def _open_logs(self) -> None:
        from . import logs
        try:
            import os
            os.startfile(str(logs.log_dir()))  # type: ignore[attr-defined]
        except Exception:
            messagebox.showinfo(APP_NAME, f"Logs are in:\n{logs.log_dir()}")

    def _toggle_startup(self, force: bool | None = None) -> None:
        want = self.startup_var.get() if force is None else force
        ok, message = winutil.set_startup(want, elevated=bool(self.cfg["run_as_admin"]))
        if not ok:
            messagebox.showinfo(APP_NAME, message)
            want = winutil.startup_state() is not None
        self.startup_var.set(want)
        self._startup_cache = want

    def _toggle_admin(self) -> None:
        want = self.admin_var.get()
        self.cfg["run_as_admin"] = want
        self.cfg.save()
        if want and not is_admin():
            if messagebox.askokcancel(APP_NAME, "TurzxDash will restart with administrator rights so it can read CPU "
                                                "temperature and fans. Windows will ask for permission once.\n\nContinue?"):
                if winutil.relaunch_as_admin(["--elevated", "--show"]):
                    self.close()
                    return
                messagebox.showerror(APP_NAME, "Windows did not allow the restart.")
            self.cfg["run_as_admin"] = False
            self.admin_var.set(False)
            self.cfg.save()
        elif not want and is_admin():
            messagebox.showinfo(APP_NAME, "Administrator mode is off from the next time you start TurzxDash.")

    # ------------------------------------------------------------------ tray / window control
    def _set_icon(self, image) -> None:
        try:
            ico = winutil.resource_path("assets/icon.ico")
            if sys.platform.startswith("win") and ico.is_file():
                self.root.iconbitmap(str(ico))
            if image is not None:
                self._icon_photo = ImageTk.PhotoImage(image.resize((64, 64)))
                self.root.iconphoto(True, self._icon_photo)
        except Exception:
            pass

    def post_command(self, command: tuple) -> None:
        """Called from the tray / single-instance threads; handled on the UI thread."""
        self.commands.put(command)

    def tray_state(self) -> dict:
        return {"mode": self.cfg["mode"], "theme": self.cfg["theme"], "themes": list(all_themes().keys()),
                "paused": self.engine.paused, "screen_off": not self.engine.screen_on, "startup": self._startup_cache}

    def show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        try:
            self.root.focus_force()
        except Exception:
            pass

    def _poll_commands(self) -> None:
        try:
            while True:
                cmd = self.commands.get_nowait()
                kind = cmd[0]
                if kind == "open":
                    self.show_window()
                elif kind == "mode":
                    self.cfg["mode"] = cmd[1]
                    self.mode_var.set(cmd[1])
                    self.engine.show_page(None)
                elif kind == "theme":
                    self.cfg["theme"], self.cfg["theme_overrides"] = cmd[1], {}
                    self._reload_themes()
                    self._sync_theme_widgets()
                    self._save_soon()
                elif kind == "pause":
                    self.engine.set_paused(not self.engine.paused)
                elif kind == "screen_off":
                    self.engine.set_screen(not self.engine.screen_on)
                elif kind == "reconnect":
                    self.engine.request_connect(self.cfg["port"] or None)
                elif kind == "startup":
                    self.startup_var.set(not self._startup_cache)
                    self._toggle_startup()
                elif kind == "quit":
                    self.close()
                    return
        except queue.Empty:
            pass
        except Exception as exc:
            self.engine.log(f"tray command failed: {exc}")
        if not self._quitting:
            self.root.after(150, self._poll_commands)

    def on_close_button(self) -> None:
        if self.cfg["close_to_tray"] and self.tray is not None:
            self.root.withdraw()
            if not self._tray_hinted:
                self._tray_hinted = True
                self.tray.notify("Still running in the tray. Right-click the icon to quit.")
        else:
            self.close()

    # ------------------------------------------------------------------ periodic refresh
    def _tick(self) -> None:
        if self._quitting:
            return
        try:
            if self.tray is not None:
                st = self.engine.status
                title = (f"TurzxDash - {'connected' if st.get('connected') else 'not connected'}"
                         f"{' (paused)' if self.engine.paused else ''}")
                if title != getattr(self, "_tray_title", None):
                    self._tray_title = title
                    self.tray.set_title(title)
            if self.root.state() == "withdrawn":          # hidden in the tray: no UI work at all
                self.root.after(1500, self._tick)
                return
        except Exception:
            pass
        try:
            frame = self.engine.last_frame
            if frame is not None:
                self._preview_img = ImageTk.PhotoImage(frame.copy())
                self.preview.configure(image=self._preview_img, width=frame.width, height=frame.height)
            st = self.engine.status
            link = "Connected" if st.get("connected") else "Not connected (preview only)"
            sent = st.get("pixels", 0)
            self.status.configure(text=f"{link} - {st.get('message', '')}    {st.get('fps', 0):.1f} fps, {sent} px sent")
            self.page_label.configure(text=f"Page: {self.engine.page_name}")
            wp = self.engine.wallpaper
            if wp.kind != "none" or wp.note:
                bits = [f"{wp.title or 'unknown'}", f"type: {wp.kind}", f"via: {wp.origin or '-'}"]
                text = "Following: " + "  |  ".join(bits)
                if wp.note:
                    text += "\n" + wp.note
                if wp.image is None:
                    text += "\n(no image could be read - using a plain background)"
            else:
                text = "No wallpaper detected yet."
            if self.engine.watcher.last_error:
                text += f"\n{self.engine.watcher.last_error}"
            self.wall_info.configure(text=text)
            rm = self.engine.rm
            if rm.error:
                self.rm_info.configure(text=rm.error)
            else:
                self.rm_info.configure(text=f"{rm.settings}\n{len(rm.active)} loaded skin(s) found in {rm.skins_dir}")
            self._refresh_skin_list()
            lines = self.engine.unsupported + self.engine.notes
            body = "\n".join(lines) if lines else "Nothing skipped."
            if self.unsup.get("1.0", "end").strip() != body:
                self.unsup.delete("1.0", "end")
                self.unsup.insert("1.0", body)
            diag = self.engine.sensors.diagnostics_text() + "\n\n" + self.engine.link.describe()
            if self.diag_box.get("1.0", "end").strip() != diag:
                self.diag_box.delete("1.0", "end")
                self.diag_box.insert("1.0", diag)
            logtext = "\n".join(self.engine.errors[-30:])
            if self.log_box.get("1.0", "end").strip() != logtext:
                self.log_box.delete("1.0", "end")
                self.log_box.insert("1.0", logtext)
        except Exception as exc:  # the UI must never die from a refresh error
            self.engine.log(f"UI refresh: {exc}")
        self.root.after(700, self._tick)

    def close(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self.cfg.save()
        if self.tray is not None:
            self.tray.stop()
        if self.instance is not None:
            self.instance.release()
        self.engine.shutdown()
        self.root.destroy()
