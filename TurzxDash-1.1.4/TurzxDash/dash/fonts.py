from __future__ import annotations

import os
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Optional

from PIL import ImageFont

_FONT_DIRS: list[Path] = []
_EXTRA_DIRS: list[Path] = []
_index: Optional[dict[str, Path]] = None
_family_index: dict[str, list[tuple[str, Path]]] = {}

KNOWN = {
    "segoe ui": ("segoeui", "segoeuib", "segoeuii", "segoeuiz"),
    "segoe ui light": ("segoeuil", "segoeuib", "segoeuili", "segoeuiz"),
    "segoe ui semibold": ("seguisb", "segoeuib", "seguisbi", "segoeuiz"),
    "arial": ("arial", "arialbd", "ariali", "arialbi"),
    "consolas": ("consola", "consolab", "consolai", "consolaz"),
    "calibri": ("calibri", "calibrib", "calibrii", "calibriz"),
    "tahoma": ("tahoma", "tahomabd", "tahoma", "tahomabd"),
    "verdana": ("verdana", "verdanab", "verdanai", "verdanaz"),
    "trebuchet ms": ("trebuc", "trebucbd", "trebucit", "trebucbi"),
    "courier new": ("cour", "courbd", "couri", "courbi"),
    "times new roman": ("times", "timesbd", "timesi", "timesbi"),
    "lucida console": ("lucon", "lucon", "lucon", "lucon"),
    "impact": ("impact", "impact", "impact", "impact"),
    "bahnschrift": ("bahnschrift", "bahnschrift", "bahnschrift", "bahnschrift"),
}

FALLBACKS = [
    "segoeui", "arial", "DejaVuSans", "Inter-Regular", "FreeSans", "LiberationSans-Regular",
]
FALLBACKS_BOLD = ["segoeuib", "arialbd", "DejaVuSans-Bold", "Inter-Bold", "FreeSansBold", "LiberationSans-Bold"]


def _font_dirs() -> list[Path]:
    if _FONT_DIRS:
        return _FONT_DIRS
    dirs: list[Path] = []
    if sys.platform.startswith("win"):
        windir = os.environ.get("WINDIR", r"C:\Windows")
        dirs.append(Path(windir) / "Fonts")
        local = os.environ.get("LOCALAPPDATA")
        if local:
            dirs.append(Path(local) / "Microsoft" / "Windows" / "Fonts")
    else:
        for root in ("/usr/share/fonts", "/usr/local/share/fonts", str(Path.home() / ".fonts"),
                     "/Library/Fonts", "/System/Library/Fonts"):
            dirs.append(Path(root))
    _FONT_DIRS.extend(dirs)
    return _FONT_DIRS


def register_font_dir(path: Path) -> None:
    """Skins ship their own fonts in @Resources\\Fonts; index them by family name."""
    global _index
    if path in _EXTRA_DIRS or not path.is_dir():
        return
    _EXTRA_DIRS.append(path)
    for file in path.rglob("*"):
        if file.suffix.lower() in (".ttf", ".otf"):
            try:
                family, style = ImageFont.truetype(str(file), 12).getname()
            except Exception:
                continue
            _family_index.setdefault(family.lower(), []).append((style.lower(), file))
    _index = None


def _build_index() -> dict[str, Path]:
    global _index
    if _index is not None:
        return _index
    index: dict[str, Path] = {}
    for root in _font_dirs() + _EXTRA_DIRS:
        if not root.is_dir():
            continue
        try:
            for file in root.rglob("*"):
                if file.suffix.lower() in (".ttf", ".otf", ".ttc"):
                    index.setdefault(file.stem.lower(), file)
        except OSError:
            continue
    _index = index
    return index


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _pick_style(candidates: list[tuple[str, Path]], bold: bool, italic: bool) -> Path:
    wanted = ("bold " if bold else "") + ("italic" if italic else "")
    wanted = wanted.strip() or "regular"
    for style, file in candidates:
        if style == wanted:
            return file
    for style, file in candidates:
        if bold == ("bold" in style) and italic == ("italic" in style or "oblique" in style):
            return file
    return candidates[0][1]


def find_font_path(face: str, bold: bool = False, italic: bool = False) -> Optional[Path]:
    face = (face or "").strip()
    if not face:
        return None
    direct = Path(face)
    if direct.suffix.lower() in (".ttf", ".otf", ".ttc") and direct.exists():
        return direct

    lower = face.lower()
    if lower in _family_index:
        return _pick_style(_family_index[lower], bold, italic)

    index = _build_index()
    if lower in KNOWN:
        regular, bd, it, bdit = KNOWN[lower]
        stem = bdit if (bold and italic) else bd if bold else it if italic else regular
        if stem.lower() in index:
            return index[stem.lower()]

    target = _norm(face)
    suffixes = ["bi", "bolditalic"] if (bold and italic) else ["b", "bd", "bold"] if bold else ["i", "italic"] if italic else ["", "regular"]
    for suffix in suffixes:
        key = target + suffix
        for stem, path in index.items():
            if _norm(stem) == key:
                return path
    for stem, path in index.items():
        n = _norm(stem)
        if n.startswith(target) and (bold == any(t in n[len(target):] for t in ("bold", "bd", "b"))):
            return path
    for stem, path in index.items():
        if _norm(stem).startswith(target):
            return path
    return None


@lru_cache(maxsize=256)
def _open(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


def load_font(face: str, size_px: float, bold: bool = False, italic: bool = False) -> ImageFont.FreeTypeFont:
    size = max(4, int(round(size_px)))
    path = find_font_path(face, bold, italic)
    if path is not None:
        try:
            return _open(str(path), size)
        except OSError:
            pass
    index = _build_index()
    for stem in (FALLBACKS_BOLD if bold else FALLBACKS):
        if stem.lower() in index:
            try:
                return _open(str(index[stem.lower()]), size)
            except OSError:
                continue
    for name in ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf", "arial.ttf", "segoeui.ttf"):
        try:
            return _open(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def text_size(font: ImageFont.FreeTypeFont, text: str) -> tuple[int, int]:
    if not text:
        return 0, 0
    left, top, right, bottom = font.getbbox(text)
    return int(right), int(max(bottom, font.size))
