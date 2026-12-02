from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from .config import app_data_dir, merge, resource_dir

BASE_THEME: dict[str, Any] = {
    "name": "Midnight",
    "font": "Segoe UI",
    "accent": "#00E5FF",
    "accent2": "#7C4DFF",
    "warn": "#FF5252",
    "text": "#FFFFFF",
    "subtext": "#B0BEC5",
    "card": [8, 12, 24, 150],      # RGBA
    "card_border": [255, 255, 255, 36],
    "card_radius": 14,
    "style": "ring",               # ring | bar | spark | text
    "glass_blur": 6,               # frosted-glass blur behind cards (0 = off)
    "clock_scale": 1.0,
    "clock_bold": True,
    "wallpaper_dim": None,         # None -> use the wallpaper settings
    "uppercase_labels": True,
}

BUILTIN_THEMES: list[dict[str, Any]] = [
    {"name": "Midnight"},
    {"name": "Sunset", "accent": "#FF8A65", "accent2": "#F06292", "card": [40, 12, 20, 140],
     "style": "bar", "font": "Segoe UI"},
    {"name": "Neon Grid", "accent": "#39FF14", "accent2": "#00E5FF", "card": [0, 0, 0, 170],
     "card_border": [57, 255, 20, 90], "card_radius": 4, "style": "spark", "font": "Consolas",
     "glass_blur": 0},
    {"name": "Glass", "accent": "#FFFFFF", "accent2": "#B3E5FC", "card": [255, 255, 255, 38],
     "card_border": [255, 255, 255, 80], "card_radius": 20, "style": "ring", "glass_blur": 10,
     "subtext": "#E0E0E0"},
    {"name": "Mono", "accent": "#EEEEEE", "accent2": "#9E9E9E", "card": [0, 0, 0, 110],
     "card_border": [255, 255, 255, 20], "card_radius": 2, "style": "bar", "font": "Segoe UI",
     "clock_bold": False, "glass_blur": 0},
    {"name": "Terminal", "accent": "#00FF6A", "accent2": "#009E40", "text": "#C8FFD9",
     "subtext": "#4CAF50", "card": [0, 18, 6, 190], "card_border": [0, 255, 106, 70],
     "card_radius": 0, "style": "text", "font": "Consolas", "glass_blur": 0},
    {"name": "Ember", "accent": "#FFB300", "accent2": "#FF6D00", "card": [30, 16, 0, 150],
     "style": "ring", "font": "Bahnschrift"},
    {"name": "Sakura", "accent": "#F48FB1", "accent2": "#CE93D8", "card": [60, 20, 45, 120],
     "card_radius": 22, "style": "ring", "glass_blur": 8},
]


def user_theme_dir() -> Path:
    path = app_data_dir() / "themes"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _from_files() -> list[dict[str, Any]]:
    themes: list[dict[str, Any]] = []
    for folder in (resource_dir() / "themes", user_theme_dir()):
        if not folder.is_dir():
            continue
        for file in sorted(folder.glob("*.json")):
            try:
                themes.append(json.loads(file.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
    return themes


def all_themes() -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for raw in BUILTIN_THEMES + _from_files():
        theme = merge(BASE_THEME, raw)
        result[theme["name"]] = theme
    return result


def get_theme(name: str, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    themes = all_themes()
    theme = deepcopy(themes.get(name) or themes["Midnight"])
    if overrides:
        theme = merge(theme, overrides)
    return theme


def save_user_theme(theme: dict[str, Any]) -> Path:
    safe = "".join(c for c in theme["name"] if c.isalnum() or c in " -_").strip() or "Custom"
    path = user_theme_dir() / f"{safe}.json"
    path.write_text(json.dumps(theme, indent=2), encoding="utf-8")
    return path


def hex_to_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)
