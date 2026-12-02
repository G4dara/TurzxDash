"""The brain: follows your wallpaper + Rainmeter skins, draws pages, pushes them to the screen."""
from __future__ import annotations

import math
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from PIL import Image

from . import rm_skin
from .config import Config
from .link import ScreenLink
from .panels import PanelRenderer
from .sensors import Sensors
from .themes import get_theme
from .wallpaper import WallpaperInfo, WallpaperWatcher, fit_wallpaper

SIZES = {0: (320, 480), 1: (320, 480), 2: (480, 320), 3: (480, 320)}


def size_for(orientation: int) -> tuple[int, int]:
    return SIZES.get(int(orientation), (480, 320))


class RainmeterSource:
    """Finds your active Rainmeter skins and keeps them loaded and updated."""

    def __init__(self) -> None:
        self.settings: Optional[Path] = None
        self.skins_dir: Optional[Path] = None
        self.active: list[rm_skin.ActiveSkin] = []
        self.global_vars: dict[str, str] = {}
        self.loaded: dict[str, rm_skin.Skin] = {}
        self._stamp: tuple = ()
        self._checked = 0.0
        self.error = ""

    def refresh(self, cfg: dict, screen: tuple[int, int], force: bool = False) -> None:
        if not force and time.time() - self._checked < 5:
            return
        self._checked = time.time()
        try:
            settings, skins = rm_skin.find_rainmeter_paths(cfg.get("settings_path", ""), cfg.get("skins_path", ""))
            self.settings, self.skins_dir = settings, skins
            if not settings or not skins:
                self.active, self.error = [], "Rainmeter not found (set the paths in the Rainmeter tab)."
                return
            stamp = (settings.stat().st_mtime_ns, str(skins))
            if stamp != self._stamp or force:
                self.active, self.global_vars = rm_skin.list_active_skins(settings, skins)
                self._stamp = stamp
                self.loaded = {k: v for k, v in self.loaded.items() if any(str(a.ini_file) == k for a in self.active)}
            self.error = ""
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"

    def enabled(self, disabled: list[str]) -> list[rm_skin.ActiveSkin]:
        off = {d.lower() for d in disabled}
        return [a for a in self.active if a.label.lower() not in off and a.config.lower() not in off]

    def skin_for(self, active: rm_skin.ActiveSkin, screen: tuple[int, int]) -> Optional[rm_skin.Skin]:
        key = str(active.ini_file)
        try:
            stamp = active.ini_file.stat().st_mtime_ns
        except OSError:
            return None
        skin = self.loaded.get(key)
        if skin is None or getattr(skin, "_stamp_ns", None) != stamp:
            skin = rm_skin.Skin(active.ini_file, self.skins_dir, self.global_vars, screen)  # type: ignore[arg-type]
            skin._stamp_ns = stamp  # type: ignore[attr-defined]
            self.loaded[key] = skin
        return skin


class Engine(threading.Thread):
    def __init__(self, cfg: Config, sensors: Optional[Sensors] = None, display=None) -> None:
        super().__init__(daemon=True, name="turzx-engine")
        self.cfg = cfg
        self.sensors = sensors or Sensors(cfg["disk_drive"]).start()
        self.link = ScreenLink(cfg, display=display, log=self.log)
        self.panels = PanelRenderer()
        self.rm = RainmeterSource()
        self.watcher = WallpaperWatcher(lambda: self.cfg["wallpaper"], self._wallpaper_changed)
        self.wallpaper = WallpaperInfo()
        self._bg_key: tuple = ()
        self._bg: Optional[Image.Image] = None
        self._stop_event = threading.Event()
        self._paused = False
        self.screen_on = True
        self.last_frame: Optional[Image.Image] = None
        self.page_name = ""
        self.status: dict[str, Any] = {"connected": False, "message": "Starting...", "fps": 0.0, "pixels": 0}
        self.errors: list[str] = []
        self.unsupported: list[str] = []
        self.notes: list[str] = []
        self._page_started = time.time()
        self._page_index = 0
        self._force_page: Optional[str] = None
        self._connect_wanted = bool(cfg["auto_connect"])
        self.on_frame: Optional[Callable[[Image.Image], None]] = None

    # ------------------------------------------------------------------ control surface (UI thread)
    def start_all(self) -> None:
        self.watcher.start()
        self.link.start()
        if self._connect_wanted:
            self.link.connect()
        self.start()

    def shutdown(self) -> None:
        self._stop_event.set()
        self.watcher.stop()
        self.sensors.stop()
        self.link.stop()
        if self.link.is_alive():
            self.link.join(2.0)

    def request_connect(self, port: Optional[str] = None) -> None:
        self._connect_wanted = True
        self.link.connect(port)

    def request_disconnect(self) -> None:
        self._connect_wanted = False
        self.link.disconnect()

    def refresh_wallpaper(self) -> None:
        self.watcher.refresh_now()

    def show_page(self, name: Optional[str]) -> None:
        self._force_page = name
        self._page_started = time.time()

    def apply_display_settings(self) -> None:
        """Called after brightness / orientation changes (non-blocking)."""
        self.link.apply_settings()

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        self.link.set_paused(self._paused)
        self.status["paused"] = self._paused

    @property
    def paused(self) -> bool:
        return self._paused

    def set_screen(self, on: bool) -> None:
        """Backlight on/off without disconnecting."""
        self.screen_on = bool(on)
        self.link.set_screen(self.screen_on)

    def log(self, message: str) -> None:
        self.errors.append(f"{datetime.now():%H:%M:%S} {message}")
        del self.errors[:-50]
        try:
            from . import logs
            logs.error(message)
        except Exception:
            pass

    # ------------------------------------------------------------------ wallpaper
    def _wallpaper_changed(self, info: WallpaperInfo) -> None:
        self.wallpaper = info
        self._bg_key = ()
        self.link.reset()

    def background(self, size: tuple[int, int], theme: dict) -> Image.Image:
        wp = self.cfg["wallpaper"]
        dim = theme.get("wallpaper_dim")
        dim = wp["dim"] if dim is None else dim
        key = (self.wallpaper.key, size, wp["fit"], round(dim, 3), round(wp["blur"], 2), id(self.wallpaper.image))
        if key != self._bg_key or self._bg is None:
            self._bg = fit_wallpaper(self.wallpaper.image, size, wp["fit"], dim, wp["blur"])
            self._bg_key = key
        return self._bg

    # ------------------------------------------------------------------ pages
    def _pages(self) -> list[tuple[str, Any]]:
        mode = self.cfg["mode"]
        rm_cfg = self.cfg["rainmeter"]
        pages: list[tuple[str, Any]] = []
        want = {"panels": mode in ("panels", "cycle"), "rainmeter": mode in ("rainmeter", "cycle"),
                "wallpaper": mode in ("wallpaper", "cycle"), "split": mode == "split"}
        if mode == "cycle":
            chosen = set(self.cfg.get("cycle_pages", ["panels", "rainmeter", "wallpaper"]))
            want = {k: k in chosen for k in want}
        if want["split"]:
            pages.append(("split", None))
        if want["panels"]:
            pages.append(("panels", None))
        if want["rainmeter"]:
            active = self.rm.enabled(rm_cfg["disabled_skins"])
            if rm_cfg["layout"] == "desktop" and active:
                pages.append(("rm_desktop", None))
            else:
                for a in active:
                    pages.append(("rm_skin", a))
        if want["wallpaper"]:
            pages.append(("wallpaper", None))
        return pages or [("panels", None)]

    def _select_page(self) -> tuple[str, Any]:
        pages = self._pages()
        if self._force_page:
            for p in pages:
                if p[0] == self._force_page:
                    return p
            return (self._force_page, None)
        if len(pages) > 1 and self.cfg["mode"] == "cycle":
            if time.time() - self._page_started >= max(2, float(self.cfg["cycle_seconds"])):
                self._page_index += 1
                self._page_started = time.time()
        self._page_index %= len(pages)
        return pages[self._page_index]

    def compose(self, size: Optional[tuple[int, int]] = None, page: Optional[tuple[str, Any]] = None) -> Image.Image:
        size = size or self._frame_size()
        theme = get_theme(self.cfg["theme"], self.cfg["theme_overrides"])
        bg = self.background(size, theme)
        kind, arg = page or self._select_page()
        now = datetime.now()
        snap = self.sensors.snapshot()
        self.page_name = kind if kind != "rm_skin" else f"Rainmeter: {arg.label}"
        if kind == "panels":
            return self.panels.render(size, bg, theme, self.cfg["panels"], snap, self.sensors.history_of,
                                      self.cfg["clock"], now)
        if kind == "wallpaper":
            if self.cfg["panels"].get("clock") or self.cfg["panels"].get("date"):
                only = {k: False for k in self.cfg["panels"]}
                only["clock"] = self.cfg["panels"].get("clock", False)
                only["date"] = self.cfg["panels"].get("date", False)
                return self.panels.render(size, bg, theme, only, snap, self.sensors.history_of, self.cfg["clock"], now)
            return bg.copy()
        if kind in ("rm_skin", "rm_desktop"):
            return self._compose_rainmeter(kind, arg, size, bg, snap, now)
        if kind == "split":
            return self._compose_split(size, bg, theme, snap, now)
        return bg.copy()

    # ------------------------------------------------------------------ split page: dashboard + Rainmeter
    def _split_rects(self, size: tuple[int, int]):
        W, H = size
        sp = self.cfg["split"]
        ratio = min(0.8, max(0.2, float(sp.get("ratio", 0.5))))
        first = bool(sp.get("dashboard_first", True))
        if W >= H:                                   # landscape: side by side
            dw = int(round(W * ratio))
            dash, rain = (0, 0, dw, H), (dw, 0, W, H)
            if not first:
                dash, rain = (W - dw, 0, W, H), (0, 0, W - dw, H)
        else:                                        # portrait: stacked
            dh = int(round(H * ratio))
            dash, rain = (0, 0, W, dh), (0, dh, W, H)
            if not first:
                dash, rain = (0, H - dh, W, H), (0, 0, W, H - dh)
        return dash, rain

    def _compose_split(self, size, bg, theme, snap, now) -> Image.Image:
        sp = self.cfg["split"]
        dash_rect, rain_rect = self._split_rects(size)
        out = bg.copy()
        dsize = (dash_rect[2] - dash_rect[0], dash_rect[3] - dash_rect[1])
        rsize = (rain_rect[2] - rain_rect[0], rain_rect[3] - rain_rect[1])
        dash = self.panels.render(dsize, bg.crop(dash_rect), theme, sp["panels"], snap, self.sensors.history_of,
                                  self.cfg["clock"], now)
        out.paste(dash, dash_rect[:2])
        label = "no skins"
        try:
            active = self.rm.enabled(self.cfg["rainmeter"]["disabled_skins"])
            region = bg.crop(rain_rect)
            if active:
                step = max(2.0, float(self.cfg["cycle_seconds"]))
                chosen = active[int(time.time() // step) % len(active)] if len(active) > 1 else active[0]
                label = chosen.label
                skin = self.rm.skin_for(chosen, self._screen_size())
                if skin is not None:
                    region = self._skin_on(region, skin, snap, now)
            out.paste(region, rain_rect[:2])
        except Exception as exc:
            self.log(f"Split Rainmeter half failed: {type(exc).__name__}: {exc}")
        self.page_name = f"Split: dashboard + {label}"
        return out

    def _skin_on(self, base_rgb: Image.Image, skin, snap, now) -> Image.Image:
        """Draw one skin, scaled to fill `base_rgb` (the region it lives in), centred."""
        rm_cfg = self.cfg["rainmeter"]
        W, H = base_rgb.size
        skin.update(snap, now, rm_cfg["measure_overrides"], self.cfg["disk_drive"])
        bx, by, bw, bh = skin.layout()
        fit = min((W - 12) / bw, (H - 12) / bh)
        scale = max(0.1, min(fit, 4.0)) * float(rm_cfg.get("scale", 1.0))
        scale = min(scale, min(W / bw, H / bh))             # never spill outside the half
        ss = 2 if bw * scale * 2 <= 1800 and bh * scale * 2 <= 1800 else 1
        img = skin.draw(scale * ss)
        if ss > 1:
            img = img.resize((max(1, img.width // ss), max(1, img.height // ss)), Image.Resampling.LANCZOS)
        self._collect_skin_notes([skin])
        base = base_rgb.convert("RGBA")
        layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
        layer.paste(img, (int((W - img.width) / 2), int((H - img.height) / 2)))
        return Image.alpha_composite(base, layer).convert("RGB")

    # ------------------------------------------------------------------ rainmeter pages
    def _screen_size(self) -> tuple[int, int]:
        try:
            if self.wallpaper.kind == "screen" and self.wallpaper.image is not None:
                return self.wallpaper.image.size
        except Exception:
            pass
        try:
            import ctypes
            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
        except Exception:
            return 1920, 1080

    def _compose_rainmeter(self, kind, arg, size, bg, snap, now) -> Image.Image:
        rm_cfg = self.cfg["rainmeter"]
        screen = self._screen_size()
        out = bg.copy() if rm_cfg.get("show_wallpaper", True) else Image.new("RGB", size, (0, 0, 0))
        W, H = size
        user_scale = float(rm_cfg.get("scale", 1.0))
        try:
            if kind == "rm_skin":
                skin = self.rm.skin_for(arg, screen)
                if skin is None:
                    return out
                skin.update(snap, now, rm_cfg["measure_overrides"], self.cfg["disk_drive"])
                bx, by, bw, bh = skin.layout()
                fit = min((W - 16) / bw, (H - 16) / bh)
                scale = max(0.1, min(fit, 4.0)) * user_scale if user_scale != 1.0 else max(0.1, min(fit, 4.0))
                ss = 2 if bw * scale * 2 <= 1800 and bh * scale * 2 <= 1800 else 1
                img = skin.draw(scale * ss)
                if ss > 1:
                    img = img.resize((max(1, img.width // ss), max(1, img.height // ss)), Image.Resampling.LANCZOS)
                self._collect_skin_notes([skin])
                base = out.convert("RGBA")
                base.alpha_composite(img, (int((W - img.width) / 2), int((H - img.height) / 2))) \
                    if img.width <= W and img.height <= H else base.paste(img, (int((W - img.width) / 2), int((H - img.height) / 2)), img)
                return base.convert("RGB")

            # desktop-miniature layout
            scale = min(W / screen[0], H / screen[1]) * user_scale
            ss = 2
            canvas = Image.new("RGBA", (int(screen[0] * scale * ss), int(screen[1] * scale * ss)), (0, 0, 0, 0))
            skins = []
            for a in self.rm.enabled(rm_cfg["disabled_skins"]):
                skin = self.rm.skin_for(a, screen)
                if skin is None:
                    continue
                skin.update(snap, now, rm_cfg["measure_overrides"], self.cfg["disk_drive"])
                bx, by, bw, bh = skin.layout()
                img = skin.draw(scale * ss)
                px = self._window_pos(a.window_x, screen[0], bw) - bx
                py = self._window_pos(a.window_y, screen[1], bh) - by
                dx, dy = int(px * scale * ss), int(py * scale * ss)
                if a.alpha < 255:
                    alpha = img.getchannel("A").point(lambda v, aa=a.alpha: int(v * aa / 255))
                    img.putalpha(alpha)
                region_x0, region_y0 = max(0, dx), max(0, dy)
                canvas_part = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
                canvas_part.paste(img, (dx, dy))
                canvas.alpha_composite(canvas_part)
                skins.append(skin)
            self._collect_skin_notes(skins)
            mini = canvas.resize((max(1, canvas.width // ss), max(1, canvas.height // ss)), Image.Resampling.LANCZOS)
            base = out.convert("RGBA")
            ox, oy = (W - mini.width) // 2, (H - mini.height) // 2
            tmp = Image.new("RGBA", base.size, (0, 0, 0, 0))
            tmp.paste(mini, (ox, oy))
            base.alpha_composite(tmp)
            return base.convert("RGB")
        except Exception as exc:
            self.log(f"Rainmeter page failed: {type(exc).__name__}: {exc}")
            traceback.print_exc()
            return out

    @staticmethod
    def _window_pos(value: str, screen_dim: int, skin_dim: float) -> float:
        value = (value or "0").strip().split("@")[0]
        right = value.endswith(("R", "r"))
        value = value.rstrip("Rr")
        try:
            if value.endswith("%"):
                number = float(value[:-1]) / 100.0 * screen_dim
            else:
                number = float(value)
        except ValueError:
            number = 0.0
        if right or number < 0:
            return screen_dim - abs(number) - skin_dim if right else screen_dim + number - skin_dim
        return number

    def _collect_skin_notes(self, skins: list) -> None:
        unsup: list[str] = []
        notes: list[str] = []
        for s in skins:
            unsup += [f"{s.config}: {u}" for u in s.unsupported]
            notes += s.notes
        self.unsupported = sorted(set(unsup))[:60]
        self.notes = sorted(set(notes))[:30]

    # ------------------------------------------------------------------ run loop
    def _frame_size(self) -> tuple[int, int]:
        return size_for(self.cfg["orientation"])

    def run(self) -> None:
        frames, fps_t = 0, time.time()
        while not self._stop_event.is_set():
            started = time.time()
            try:
                self.rm.refresh(self.cfg["rainmeter"], self._screen_size())
                frame = self.compose()
                self.last_frame = frame
                if self.on_frame:
                    self.on_frame(frame)
                if not self._paused:
                    self.link.submit(frame)
                self.status.update(self.link.snapshot())
                frames += 1
                if time.time() - fps_t >= 3:
                    self.status["fps"] = frames / (time.time() - fps_t)
                    frames, fps_t = 0, time.time()
            except Exception as exc:
                msg = f"{type(exc).__name__}: {exc}"
                self.log(msg)
            wait = max(0.05, float(self.cfg["interval"]) - (time.time() - started))
            self._stop_event.wait(wait)
