"""Rainmeter .ini parsing: sections, @Include files, #variables#."""
from __future__ import annotations

import re
from collections import OrderedDict
from pathlib import Path
from typing import Optional


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


class Section:
    def __init__(self, name: str) -> None:
        self.name = name
        self.options: "OrderedDict[str, str]" = OrderedDict()   # lower key -> value
        self.keys: dict[str, str] = {}                          # lower key -> original case

    def set(self, key: str, value: str) -> None:
        low = key.lower()
        self.options[low] = value
        self.keys.setdefault(low, key)

    def get(self, key: str, default: Optional[str] = None) -> Optional[str]:
        return self.options.get(key.lower(), default)


class Ini:
    def __init__(self) -> None:
        self.sections: "OrderedDict[str, Section]" = OrderedDict()   # lower name -> Section

    def section(self, name: str, create: bool = False) -> Optional[Section]:
        low = name.lower()
        if low not in self.sections and create:
            self.sections[low] = Section(name)
        return self.sections.get(low)

    def get(self, section: str, key: str, default: Optional[str] = None) -> Optional[str]:
        sec = self.sections.get(section.lower())
        return sec.get(key, default) if sec else default


def parse_text(text: str) -> list[tuple[str, str, str]]:
    """Return a flat list of (section, key, value) preserving order."""
    items: list[tuple[str, str, str]] = []
    current = ""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(";"):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            current = stripped[1:-1].strip()
            items.append((current, "", ""))
            continue
        if "=" in stripped:
            key, _, value = stripped.partition("=")
            items.append((current, key.strip(), value.strip()))
    return items


_VAR = re.compile(r"#([^#\r\n]+?)#")


class VarContext:
    """Variables + built-in path variables for one skin."""

    def __init__(self, builtins: dict[str, str]) -> None:
        self.vars: dict[str, str] = {k.lower(): v for k, v in builtins.items()}

    def set(self, name: str, value: str) -> None:
        self.vars[name.lower()] = value

    def expand(self, text: str, depth: int = 0) -> str:
        if "#" not in text or depth > 8:
            return text

        def repl(m: re.Match) -> str:
            name = m.group(1).lower()
            if name in self.vars:
                return self.vars[name]
            if name == "*":
                return "#"
            return m.group(0)

        out = _VAR.sub(repl, text)
        if out != text and "#" in out:
            return self.expand(out, depth + 1)
        return out.replace("#*#", "#")


def load_ini(path: Path, ctx: VarContext, ini: Optional[Ini] = None, _depth: int = 0) -> Ini:
    """Load `path` and everything it @Includes into one Ini (later options override earlier)."""
    ini = ini or Ini()
    if _depth > 6 or not path.is_file():
        return ini
    section: Optional[Section] = None
    for sec_name, key, value in parse_text(read_text(path)):
        if key == "":
            section = ini.section(sec_name, create=True)
            continue
        if sec_name == "" and section is None:
            section = ini.section("", create=True)
        if key.lower().startswith("@include"):
            target = ctx.expand(value)
            inc = Path(target)
            if not inc.is_absolute():
                inc = path.parent / target
            load_ini(inc, ctx, ini, _depth + 1)
            section = ini.section(sec_name, create=True) if sec_name else section
            continue
        target_section = ini.section(sec_name, create=True)
        target_section.set(key, value)
        if sec_name.lower() == "variables":
            ctx.set(key, ctx.expand(value))
    return ini
