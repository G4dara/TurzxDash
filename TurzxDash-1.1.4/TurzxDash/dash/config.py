from __future__ import annotations

import json
import os
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

from . import APP_NAME


def app_data_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    path = Path(base) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def resource_dir() -> Path:
    """Folder that holds the bundled themes (works from source and from a PyInstaller EXE)."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))


PANEL_KEYS = ["clock", "date", "cpu", "gpu", "ram", "disk", "net", "uptime", "battery", "temps"]

DEFAULTS: dict[str, Any] = {
    "port": "",
    "orientation": 2,           # 2 = landscape 480x320
    "brightness": 80,
    "auto_connect": True,
    "start_minimized": False,
    # wallpaper | panels | rainmeter | split | cycle
    "mode": "cycle",
    "cycle_seconds": 8,
    "cycle_pages": ["panels", "rainmeter", "wallpaper"],   # also: "split"
    "interval": 1.0,            # seconds between frames
    "wallpaper": {
        "source": "auto",       # auto | wallpaper_engine | windows | custom
        "custom_path": "",
        "fit": "cover",         # cover | contain | stretch
        "dim": 0.30,
        "blur": 0.0,
        "video_position": 0.15,  # which part of a video wallpaper to use as the still
        "monitor": 0,
    },
    "rainmeter": {
        "layout": "fit",        # fit (scale skins to fill the screen) | desktop (mini copy of your desktop)
        "scale": 1.0,
        "disabled_skins": [],
        "measure_overrides": {},  # {"MeasureName": "gpu_load"} to feed a plugin measure from our sensors
        "settings_path": "",
        "skins_path": "",
        "show_wallpaper": True,
    },
    "panels": {
        "clock": True, "date": True, "cpu": True, "gpu": True, "ram": True,
        "disk": True, "net": True, "uptime": False, "battery": False, "temps": True,
    },
    "clock": {"hour24": True, "seconds": False, "date_format": "%A, %d %B %Y"},
    "split": {
        "ratio": 0.5,               # share of the screen used by the dashboard
        "dashboard_first": True,    # dashboard on the left (landscape) / top (portrait)
        "panels": {
            "clock": True, "date": False, "cpu": True, "gpu": True, "ram": True,
            "disk": False, "net": False, "uptime": False, "battery": False, "temps": True,
        },
    },
    "run_as_admin": False,          # needed for CPU temperature + fan speed
    "close_to_tray": True,
    "disk_drive": "C:\\",
    "theme": "Midnight",
    "theme_overrides": {},
}


def merge(base: dict, override: dict) -> dict:
    out = deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


class Config:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (app_data_dir() / "config.json")
        self.data: dict[str, Any] = deepcopy(DEFAULTS)
        self.load()

    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.data = merge(DEFAULTS, raw)
        except (OSError, ValueError):
            self.data = deepcopy(DEFAULTS)

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.data[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)
