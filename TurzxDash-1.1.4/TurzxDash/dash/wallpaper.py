"""Find whatever wallpaper you are using right now and turn it into a still image.

Order of detection (source = "auto"):
  1. Wallpaper Engine  - `wallpaper64.exe -control getWallpaper`, falling back to its config.json
  2. Windows wallpaper - SystemParametersInfo / TranscodedWallpaper
Video wallpapers are turned into a still frame; scene / web wallpapers use their preview image
(or, if you pick the "screen" source, a screenshot of the monitor).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from PIL import Image, ImageFilter, ImageOps, ImageSequence

from . import proc
from .config import app_data_dir

IS_WINDOWS = sys.platform.startswith("win")
WE_APP_ID = "431960"
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif", ".tif", ".tiff"}
VIDEO_EXT = {".mp4", ".webm", ".mkv", ".avi", ".mov", ".m4v", ".wmv"}


@dataclass
class WallpaperInfo:
    key: str = ""                 # changes whenever the wallpaper changes
    title: str = ""
    kind: str = "none"            # image | video | scene | web | application | screen | none
    origin: str = ""              # wallpaper_engine | windows | custom | screen
    path: str = ""
    note: str = ""
    image: Optional[Image.Image] = field(default=None, repr=False)


# --------------------------------------------------------------------------- helpers
def is_process_running(*names: str) -> bool:
    try:
        import psutil
    except ImportError:
        return False
    wanted = {n.lower() for n in names}
    for proc in psutil.process_iter(["name"]):
        try:
            if (proc.info["name"] or "").lower() in wanted:
                return True
        except Exception:
            continue
    return False


# --------------------------------------------------------------------------- Windows
def windows_wallpaper_path() -> Optional[Path]:
    if not IS_WINDOWS:
        return None
    import ctypes
    buf = ctypes.create_unicode_buffer(520)
    ctypes.windll.user32.SystemParametersInfoW(0x0073, 520, buf, 0)  # SPI_GETDESKWALLPAPER
    if buf.value and Path(buf.value).is_file():
        return Path(buf.value)
    transcoded = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Themes" / "TranscodedWallpaper"
    if transcoded.is_file():
        return transcoded
    return None


# --------------------------------------------------------------------------- Wallpaper Engine
def _steam_libraries() -> list[Path]:
    roots: list[Path] = []
    candidates: list[Path] = []
    if IS_WINDOWS:
        try:
            import winreg
            for hive, sub, name in (
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
            ):
                try:
                    with winreg.OpenKey(hive, sub) as key:
                        candidates.append(Path(winreg.QueryValueEx(key, name)[0]))
                except OSError:
                    continue
        except ImportError:
            pass
        for env in ("ProgramFiles(x86)", "ProgramFiles"):
            if os.environ.get(env):
                candidates.append(Path(os.environ[env]) / "Steam")
        for letter in "CDEFGH":
            candidates.append(Path(f"{letter}:\\Steam"))
            candidates.append(Path(f"{letter}:\\SteamLibrary"))
            candidates.append(Path(f"{letter}:\\Program Files (x86)\\Steam"))
    else:
        candidates += [Path.home() / ".steam" / "steam", Path.home() / ".local" / "share" / "Steam"]

    for base in candidates:
        if base.is_dir() and base not in roots:
            roots.append(base)
        vdf = base / "steamapps" / "libraryfolders.vdf"
        if vdf.is_file():
            try:
                text = vdf.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for match in re.finditer(r'"path"\s+"([^"]+)"', text):
                lib = Path(match.group(1).replace("\\\\", "\\"))
                if lib.is_dir() and lib not in roots:
                    roots.append(lib)
    return roots


def find_wallpaper_engine() -> Optional[Path]:
    for lib in _steam_libraries():
        folder = lib / "steamapps" / "common" / "wallpaper_engine"
        if folder.is_dir():
            return folder
    return None


def _workshop_dirs(install: Optional[Path]) -> list[Path]:
    dirs = []
    for lib in _steam_libraries():
        dirs.append(lib / "steamapps" / "workshop" / "content" / WE_APP_ID)
    if install:
        dirs.append(install / "projects" / "myprojects")
        dirs.append(install / "projects" / "defaultprojects")
    return [d for d in dirs if d.is_dir()]


def _resolve_project(raw: str, install: Optional[Path]) -> Optional[Path]:
    """Turn a path / id from config.json or getWallpaper into a project.json path."""
    raw = (raw or "").strip().strip('"')
    if not raw:
        return None
    raw = raw.replace("/", os.sep) if IS_WINDOWS else raw.replace("\\", "/")
    candidates: list[Path] = []
    p = Path(raw)
    candidates.append(p)
    if install:
        candidates.append(install / raw)
        candidates.append(install / "projects" / raw)
        stripped = re.sub(r"^(\.\.?[\\/])+", "", raw)
        candidates.append(install / stripped)
        candidates.append(install / "projects" / stripped)
    if raw.isdigit():
        for d in _workshop_dirs(install):
            candidates.append(d / raw)
    for d in _workshop_dirs(install):
        candidates.append(d / Path(raw).name)

    for cand in candidates:
        try:
            if cand.is_file() and cand.name.lower() == "project.json":
                return cand
            if cand.is_dir() and (cand / "project.json").is_file():
                return cand / "project.json"
            if cand.is_file():           # e.g. path to the video/pkg itself -> look beside it
                sibling = cand.parent / "project.json"
                if sibling.is_file():
                    return sibling
        except OSError:
            continue
    return None


def _walk_json(node, found: list[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "file" and isinstance(value, str):
                found.append(value)
            elif key == "items" and isinstance(value, list):
                for item in value:
                    if isinstance(item, str):
                        found.append(item)
            _walk_json(value, found)
    elif isinstance(node, list):
        for item in node:
            _walk_json(item, found)


def we_config_candidates(install: Optional[Path], monitor: int = 0) -> list[str]:
    """All wallpaper references for the chosen monitor in Wallpaper Engine's config.json."""
    if not install:
        return []
    cfg = install / "config.json"
    if not cfg.is_file():
        return []
    try:
        data = json.loads(cfg.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, ValueError):
        return []

    selected: list[dict] = []

    def find(node) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key.lower() == "selectedwallpapers" and isinstance(value, dict):
                    selected.append(value)
                else:
                    find(value)
        elif isinstance(node, list):
            for item in node:
                find(item)

    find(data)
    if not selected:
        return []
    table = selected[0]
    keys = sorted(table.keys())
    wanted = f"Monitor{monitor}"
    chosen = table.get(wanted)
    if chosen is None:
        chosen = table[keys[min(monitor, len(keys) - 1)]] if keys else None
    if chosen is None:
        return []
    found: list[str] = []
    _walk_json(chosen, found)
    return found


_cli_cache: dict = {"t": 0.0, "mon": None, "val": None, "cfg_stamp": None}


def we_get_wallpaper_cli(install: Optional[Path], monitor: int = 0, force: bool = False) -> Optional[str]:
    """`wallpaper64.exe -control getWallpaper` - the only way to see which playlist item is showing.
    Launched hidden, and at most every 15 s (or immediately when Wallpaper Engine's config.json changes)."""
    if not install or not IS_WINDOWS:
        return None
    try:
        stamp = (install / "config.json").stat().st_mtime_ns
    except OSError:
        stamp = None
    fresh = (time.time() - _cli_cache["t"] < 15.0 and _cli_cache["mon"] == monitor
             and _cli_cache["cfg_stamp"] == stamp and not force)
    if fresh:
        return _cli_cache["val"]
    value: Optional[str] = None
    for exe in ("wallpaper64.exe", "wallpaper32.exe"):
        path = install / exe
        if not path.is_file():
            continue
        text = proc.run([str(path), "-control", "getWallpaper", "-monitor", str(monitor)], 4.0).strip().splitlines()
        if text and text[-1].strip():
            value = text[-1].strip()
            break
    _cli_cache.update(t=time.time(), mon=monitor, val=value, cfg_stamp=stamp)
    return value


def detect_wallpaper_engine(monitor: int = 0) -> Optional[tuple[Path, str]]:
    """Return (project.json, how-we-found-it) for the active Wallpaper Engine wallpaper."""
    install = find_wallpaper_engine()
    if install is None:
        return None
    raw = we_get_wallpaper_cli(install, monitor)
    if raw:
        project = _resolve_project(raw, install)
        if project:
            return project, "getWallpaper"
    for raw in we_config_candidates(install, monitor):
        project = _resolve_project(raw, install)
        if project:
            return project, "config.json"
    return None


# --------------------------------------------------------------------------- stills
def _first_frame_uncached(path: Path, pick: float = 0.5) -> Optional[Image.Image]:
    try:
        with Image.open(path) as im:
            frames = getattr(im, "n_frames", 1)
            if frames > 1:
                im.seek(max(0, min(frames - 1, int(frames * pick))))
            return im.convert("RGB").copy()
    except Exception:
        return None


def _video_still_uncached(path: Path, position: float = 0.15) -> Optional[Image.Image]:
    try:
        import cv2
    except ImportError:
        return None
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            return None
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total > 1:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * max(0.0, min(0.95, position))))
        ok, frame = cap.read()
        if not ok:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = cap.read()
        if not ok:
            return None
        return Image.fromarray(frame[..., ::-1])
    finally:
        cap.release()


def screen_still(monitor: int = 0) -> Optional[Image.Image]:
    try:
        import mss
        with mss.mss() as sct:
            mons = sct.monitors
            mon = mons[min(len(mons) - 1, monitor + 1)]
            shot = sct.grab(mon)
            return Image.frombytes("RGB", shot.size, shot.rgb)
    except Exception:
        return None


def load_project(project_json: Path, video_position: float) -> WallpaperInfo:
    folder = project_json.parent
    try:
        meta = json.loads(project_json.read_text(encoding="utf-8-sig", errors="ignore"))
    except (OSError, ValueError):
        meta = {}
    kind = str(meta.get("type", "")).lower() or "scene"
    title = str(meta.get("title", folder.name))
    main = meta.get("file")
    preview = meta.get("preview")
    info = WallpaperInfo(
        key=f"we:{project_json}:{project_json.stat().st_mtime_ns}",
        title=title, kind=kind, origin="wallpaper_engine", path=str(project_json),
    )
    img: Optional[Image.Image] = None
    if kind == "video" and main and (folder / main).is_file():
        img = video_still(folder / main, video_position)
        if img is None:
            info.note = "Could not read the video, using its preview."
    elif kind in ("image",) and main and (folder / main).is_file():
        img = _first_frame(folder / main)
    if img is None and preview and (folder / preview).is_file():
        img = _first_frame(folder / str(preview), 0.5)
        if kind in ("scene", "web", "application"):
            info.note = f"'{kind}' wallpaper: using its preview image (it can't be rendered here). " \
                        f"Use the 'Screen capture' source for an exact copy."
    if img is None:
        for name in ("preview.gif", "preview.jpg", "preview.png", "preview.jpeg"):
            if (folder / name).is_file():
                img = _first_frame(folder / name)
                break
    info.image = img
    return info


# --------------------------------------------------------------------------- resolver
def resolve(settings: dict) -> WallpaperInfo:
    source = settings.get("source", "auto")
    monitor = int(settings.get("monitor", 0))
    position = float(settings.get("video_position", 0.15))

    if source == "custom":
        path = Path(settings.get("custom_path", ""))
        if path.suffix.lower() in VIDEO_EXT:
            img = video_still(path, position)
            kind = "video"
        else:
            img = _first_frame(path)
            kind = "image"
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            stamp = 0
        return WallpaperInfo(key=f"custom:{path}:{stamp}", title=path.name, kind=kind,
                             origin="custom", path=str(path), image=img)

    if source == "screen":
        img = screen_still(monitor)
        return WallpaperInfo(key=f"screen:{int(time.time() // 30)}", title="Screen capture",
                             kind="screen", origin="screen", image=img)

    if source in ("auto", "wallpaper_engine"):
        found = detect_wallpaper_engine(monitor)
        if found:
            info = load_project(found[0], position)
            info.note = (info.note + f" (detected via {found[1]})").strip()
            if info.image is not None:
                return info
    if source == "wallpaper_engine":
        return WallpaperInfo(note="Wallpaper Engine wallpaper not found.")

    path = windows_wallpaper_path()
    if path:
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            stamp = 0
        return WallpaperInfo(key=f"win:{path}:{stamp}", title=path.name, kind="image",
                             origin="windows", path=str(path), image=_first_frame(path))
    return WallpaperInfo(note="No wallpaper detected.")


def fit_wallpaper(image: Optional[Image.Image], size: tuple[int, int], fit: str = "cover",
                  dim: float = 0.3, blur: float = 0.0, fallback_colors=((10, 14, 30), (30, 20, 60))) -> Image.Image:
    if image is None:
        h = size[1]
        grad = np.linspace(0, 1, h)[:, None, None]
        a = np.array(fallback_colors[0], dtype=np.float32)
        b = np.array(fallback_colors[1], dtype=np.float32)
        arr = (a * (1 - grad) + b * grad) * np.ones((1, size[0], 1), dtype=np.float32)
        out = Image.fromarray(arr.astype(np.uint8), "RGB")
    elif fit == "stretch":
        out = image.convert("RGB").resize(size, Image.Resampling.LANCZOS)
    elif fit == "contain":
        contained = ImageOps.contain(image.convert("RGB"), size, Image.Resampling.LANCZOS)
        bg = image.convert("RGB").resize((16, 16)).resize(size, Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(20))
        bg.paste(contained, ((size[0] - contained.width) // 2, (size[1] - contained.height) // 2))
        out = bg
    else:
        out = ImageOps.fit(image.convert("RGB"), size, Image.Resampling.LANCZOS, centering=(0.5, 0.5))
    if blur > 0:
        out = out.filter(ImageFilter.GaussianBlur(blur))
    if dim > 0:
        out = Image.blend(out, Image.new("RGB", size, (0, 0, 0)), min(0.95, dim))
    return out


class WallpaperWatcher(threading.Thread):
    """Polls in the background so a wallpaper change shows up on the screen by itself."""

    def __init__(self, get_settings: Callable[[], dict], on_change: Callable[[WallpaperInfo], None],
                 poll_seconds: float = 4.0) -> None:
        super().__init__(daemon=True, name="wallpaper-watcher")
        self.get_settings = get_settings
        self.on_change = on_change
        self.poll = poll_seconds
        self._stop_event = threading.Event()
        self._wake = threading.Event()
        self.current = WallpaperInfo()
        self.last_error = ""

    def refresh_now(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake.set()

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                info = resolve(self.get_settings())
                if info.key != self.current.key or (info.image is not None and self.current.image is None):
                    self.current = info
                    self.on_change(info)
                self.last_error = ""
            except Exception as exc:  # never let the watcher die
                self.last_error = f"{type(exc).__name__}: {exc}"
            self._wake.wait(self.poll)
            self._wake.clear()


# --- memoised decoders: the watcher polls every few seconds, never re-decode an unchanged file --------------------
_STILLS: dict = {}


def _memo(kind: str, path, extra, fn):
    p = Path(path)
    try:
        st = p.stat()
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        return fn(p) if extra is None else fn(p, extra)
    key = (kind, str(p), stamp, extra)
    if key in _STILLS:
        return _STILLS[key]
    img = fn(p) if extra is None else fn(p, extra)
    if img is not None:
        if len(_STILLS) >= 4:
            _STILLS.pop(next(iter(_STILLS)))
        _STILLS[key] = img
    return img


def _first_frame(path, pick=0.5):
    return _memo("img", path, round(float(pick), 3), _first_frame_uncached)


def video_still(path, position=0.15):
    return _memo("vid", path, round(float(position), 3), _video_still_uncached)
