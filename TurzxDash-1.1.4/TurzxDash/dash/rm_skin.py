"""Load and draw a Rainmeter skin (.ini) without Rainmeter.

Supported measures : Calc, CPU, PhysicalMemory, SwapMemory, FreeDiskSpace, NetIn/NetOut/NetTotal,
                     Time, Uptime, String, Loop, plus plugin measures that look like CPU/GPU/RAM/disk/net
                     counters (UsageMonitor, SysInfo, PowerPlugin, HWiNFO-style names).
Supported meters   : String, Image, Bar, Roundline, Line, Histogram, Rotator, Shape (rectangle / ellipse /
                     line), Button (as its image).
Not supported      : Lua scripts, WebParser, Bitmap meters, mouse actions, Lua-drawn content, SVG images.
Anything skipped is listed in skin.unsupported so the UI can tell you.
"""
from __future__ import annotations

import math
import os
import re
import socket
import sys
import time
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np
import psutil
from PIL import Image, ImageDraw, ImageFont

from . import fonts
from .rm_formula import try_evaluate
from .rm_ini import Ini, Section, VarContext, load_ini

IS_WINDOWS = sys.platform.startswith("win")
_REF = re.compile(r"\[([^\[\]\r\n]+)\]")
_MEASURE_ONLY = {"rainmeter", "metadata", "variables"}


# ---------------------------------------------------------------------------- small parsers
def parse_color(text: str, default=(0, 0, 0, 255)) -> tuple[int, int, int, int]:
    text = (text or "").strip()
    if not text:
        return default
    if "," in text:
        try:
            parts = [int(float(p.strip())) for p in text.split(",")]
        except ValueError:
            return default
        parts += [255] * (4 - len(parts)) if len(parts) < 4 else []
        return tuple(max(0, min(255, p)) for p in parts[:4])  # type: ignore[return-value]
    if re.fullmatch(r"[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", text):
        r, g, b = int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
        a = int(text[6:8], 16) if len(text) == 8 else 255
        return r, g, b, a
    return default


def strftime(fmt: str, dt: datetime) -> str:
    fmt = fmt.replace("%#", "%-") if not IS_WINDOWS else fmt.replace("%-", "%#")
    try:
        return dt.strftime(fmt)
    except ValueError:
        return dt.strftime("%H:%M:%S")


def fmt_number(value: float, decimals: int) -> str:
    if decimals <= 0:
        return f"{int(round(value))}" if abs(value) < 1e15 else f"{value:.0f}"
    return f"{value:.{decimals}f}"


def trim_float(value: float) -> str:
    text = f"{value:.5f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def autoscale(value: float, mode: int, decimals: int) -> str:
    base = 1000.0 if mode in (2, 4) else 1024.0
    units = ["", "K", "M", "G", "T"] if mode in (1, 2) else ["", "k", "M", "G", "T"]
    idx = 0
    while abs(value) >= base and idx < len(units) - 1:
        value /= base
        idx += 1
    return f"{value:.{max(decimals, 0 if idx == 0 else 1)}f}{units[idx]}"


# ---------------------------------------------------------------------------- measures
class Measure:
    def __init__(self, name: str, section: Section) -> None:
        self.name = name
        self.sec = section
        self.type = (section.get("Measure", "") or "").strip().lower()
        self.value = 0.0
        self.string: Optional[str] = None
        self.min = 0.0
        self.max = 1.0
        self.auto_max = 0.0
        self.counter = None
        self.last_error = ""

    @property
    def is_string(self) -> bool:
        return self.string is not None

    @property
    def fraction(self) -> float:
        span = self.max - self.min
        if span == 0:
            return 0.0
        return max(0.0, min(1.0, (self.value - self.min) / span))


class Context:
    def __init__(self, sensors: dict[str, Any], now: Optional[datetime] = None,
                 screen: tuple[int, int] = (1920, 1080), overrides: Optional[dict[str, str]] = None,
                 disk_drive: str = "C:\\") -> None:
        self.s = sensors
        self.now = now or datetime.now()
        self.screen = screen
        self.overrides = {k.lower(): v for k, v in (overrides or {}).items()}
        self.disk_drive = disk_drive


# keyword guesses for plugin measures we can't run (HWiNFO, SpeedFan, OpenHardwareMonitor, ...)
def guess_sensor_key(text: str) -> Optional[str]:
    t = text.lower()
    gpu = "gpu" in t or "graphics" in t or "vram" in t or "nvidia" in t or "radeon" in t
    cpu = "cpu" in t or "processor" in t or "core" in t
    if "temp" in t:
        return "gpu_temp" if gpu else "cpu_temp" if cpu or not gpu else None
    if "fan" in t or "rpm" in t:
        return "fan"
    if gpu:
        if "mem" in t or "vram" in t:
            return "gpu_mem"
        if "clock" in t or "freq" in t or "mhz" in t:
            return "gpu_clock"
        if "power" in t or "watt" in t:
            return "gpu_power"
        return "gpu"
    if cpu:
        if "clock" in t or "freq" in t or "mhz" in t:
            return "cpu_clock"
        return "cpu"
    if "ram" in t or "memory" in t or "mem" in t:
        return "ram"
    if "disk" in t and ("read" in t):
        return "disk_read"
    if "disk" in t and ("write" in t):
        return "disk_write"
    if "disk" in t or "drive" in t:
        return "disk"
    if ("net" in t or "network" in t) and ("up" in t or "sent" in t or "out" in t):
        return "net_up"
    if "net" in t or "network" in t or "down" in t or "recv" in t:
        return "net_down"
    if "battery" in t:
        return "battery"
    return None


SENSOR_MAX = {
    "cpu": 100, "gpu": 100, "ram": 100, "disk": 100, "swap": 100, "battery": 100, "gpu_mem": 100,
    "cpu_temp": 100, "gpu_temp": 100, "cpu_clock": 6000, "gpu_clock": 3000, "gpu_power": 500, "fan": 5000,
}


# ---------------------------------------------------------------------------- skin
class Skin:
    def __init__(self, ini_path: Path, skins_root: Path, global_vars: Optional[dict[str, str]] = None,
                 screen: tuple[int, int] = (1920, 1080)) -> None:
        self.path = Path(ini_path)
        self.skins_root = Path(skins_root)
        rel = self.path.parent.relative_to(self.skins_root) if self.path.is_relative_to(self.skins_root) else Path(self.path.parent.name)
        self.config = str(rel).replace("/", "\\")
        self.root_config = rel.parts[0] if rel.parts else self.path.parent.name
        self.resources = self.skins_root / self.root_config / "@Resources"
        self.screen = screen
        self.unsupported: "OrderedDict[str, None]" = OrderedDict()
        self.notes: list[str] = []

        builtins = {
            "@": str(self.resources) + os.sep,
            "CURRENTPATH": str(self.path.parent) + os.sep,
            "CURRENTFILE": self.path.name,
            "CURRENTCONFIG": self.config,
            "ROOTCONFIG": self.root_config,
            "ROOTCONFIGPATH": str(self.skins_root / self.root_config) + os.sep,
            "SKINSPATH": str(self.skins_root) + os.sep,
            "SCREENAREAWIDTH": str(screen[0]), "SCREENAREAHEIGHT": str(screen[1]),
            "WORKAREAWIDTH": str(screen[0]), "WORKAREAHEIGHT": str(screen[1]),
            "CRLF": "\n", "PROGRAMPATH": "", "SETTINGSPATH": "", "PROGRAMDRIVE": "C:",
            "CURRENTSECTION": "",
        }
        for key, value in (global_vars or {}).items():
            builtins.setdefault(key, value)
        self.ctx = VarContext(builtins)
        self.ini: Ini = load_ini(self.path, self.ctx)

        if self.resources.is_dir():
            for sub in ("Fonts", "fonts"):
                fonts.register_font_dir(self.resources / sub)
        fonts.register_font_dir(self.path.parent / "Fonts")

        self.measures: "OrderedDict[str, Measure]" = OrderedDict()
        self.meters: list[tuple[str, Section]] = []
        self._styles: dict[str, Section] = {}
        self._build()

        self.meter_rects: dict[str, tuple[float, float, float, float]] = {}
        self._hist: dict[str, deque] = {}
        self._img_cache: dict[tuple, Optional[Image.Image]] = {}
        self._started = time.time()
        self._loop_state: dict[str, float] = {}
        self._net_max = {"net_down": 1.0, "net_up": 1.0}
        self.bbox = (0.0, 0.0, 1.0, 1.0)

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        for low, sec in self.ini.sections.items():
            if low in _MEASURE_ONLY:
                continue
            if sec.get("Measure") is not None:
                self.measures[sec.name] = Measure(sec.name, sec)
            elif sec.get("Meter") is not None:
                self.meters.append((sec.name, self._merge_styles(sec)))
            else:
                self._styles[low] = sec
        # a style section may itself be a meter/measure name (rare) - ignore

    def _merge_styles(self, sec: Section, depth: int = 0) -> Section:
        merged = Section(sec.name)
        style_names = [s.strip() for s in (sec.get("MeterStyle", "") or "").split("|") if s.strip()]
        if depth < 5:
            for style_name in style_names:
                style = self._styles.get(self.ctx.expand(style_name).lower())
                if style is None:
                    continue
                for k, v in self._merge_styles(style, depth + 1).options.items():
                    merged.set(k, v)
        for k, v in sec.options.items():
            merged.set(sec.keys[k], v)
        return merged

    # ------------------------------------------------------------------ option helpers
    def _expand(self, text: Optional[str], section_name: str = "") -> str:
        if text is None:
            return ""
        self.ctx.vars["currentsection"] = section_name
        text = self.ctx.expand(text)
        if "[" in text:
            text = _REF.sub(lambda m: self._ref(m.group(1)), text)
        return text

    def _ref(self, inner: str) -> str:
        original = f"[{inner}]"
        if inner.startswith("*") and inner.endswith("*"):
            return original
        if inner.startswith("#"):
            value = self.ctx.vars.get(inner[1:].lower())
            return self.ctx.expand(value) if value is not None else original
        if inner.startswith("&"):
            name, _, option = inner[1:].partition(":")
            rect = self.meter_rects.get(name.lower())
            if rect is None:
                return original
            idx = {"x": 0, "y": 1, "w": 2, "h": 3}.get(option.lower())
            return trim_float(rect[idx]) if idx is not None else original
        name, _, mod = inner.partition(":")
        m = self.measures.get(name)
        if m is None:
            for key, measure in self.measures.items():
                if key.lower() == name.lower():
                    m = measure
                    break
        if m is None:
            return original
        mod_l = mod.strip().lower()
        if not mod_l:
            return m.string if m.is_string else trim_float(m.value)
        if mod_l == "%":
            return str(int(round(m.fraction * 100)))
        if mod_l in ("maxvalue", "max"):
            return trim_float(m.max)
        if mod_l in ("minvalue", "min"):
            return trim_float(m.min)
        if mod_l.lstrip("-").isdigit():
            return fmt_number(m.value, int(mod_l))
        if mod_l.startswith("/"):
            try:
                return trim_float(m.value / float(mod_l[1:]))
            except (ValueError, ZeroDivisionError):
                return trim_float(m.value)
        return m.string if m.is_string else trim_float(m.value)

    def opt(self, sec: Section, key: str, default: str = "") -> str:
        raw = sec.get(key)
        if raw is None:
            return default
        return self._expand(raw, sec.name).strip()

    def num(self, sec: Section, key: str, default: float = 0.0) -> float:
        text = self.opt(sec, key, "")
        return self.to_num(text, default)

    def to_num(self, text: str, default: float = 0.0) -> float:
        text = (text or "").strip()
        if not text:
            return default
        try:
            return float(text)
        except ValueError:
            pass
        if text.startswith("(") and text.endswith(")"):
            return try_evaluate(text[1:-1], default)
        return try_evaluate(text, default)

    def mark_unsupported(self, label: str) -> None:
        self.unsupported[label] = None

    # ------------------------------------------------------------------ measure update
    def update(self, sensors: dict[str, Any], now: Optional[datetime] = None,
               overrides: Optional[dict[str, str]] = None, disk_drive: str = "C:\\") -> None:
        ctx = Context(sensors, now, self.screen, overrides, disk_drive)
        for m in self.measures.values():
            try:
                self._compute(m, ctx)
                self._apply_common(m)
            except Exception as exc:  # a broken measure must never kill the frame
                m.last_error = f"{type(exc).__name__}: {exc}"

    def _apply_common(self, m: Measure) -> None:
        sub = self.opt(m.sec, "Substitute", "")
        if sub:
            pairs = re.findall(r'"((?:[^"]|\\")*)"\s*:\s*"((?:[^"]|\\")*)"', sub)
            text = m.string if m.is_string else fmt_number(m.value, 0)
            regex = self.opt(m.sec, "RegExpSubstitute", "0") == "1"
            for a, b in pairs:
                if regex:
                    text = re.sub(a, b.replace("%", "\\"), text)
                elif a == "":
                    text = b if text == "" else text
                else:
                    text = text.replace(a, b)
            if pairs:
                m.string = text

    def _set_range(self, m: Measure, default_min: float, default_max: float) -> None:
        m.min = self.num(m.sec, "MinValue", default_min)
        m.max = self.num(m.sec, "MaxValue", default_max)

    def _compute(self, m: Measure, c: Context) -> None:
        s = c.s
        t = m.type
        if t == "calc":
            formula = self.opt(m.sec, "Formula", "0")
            m.value = try_evaluate(formula, 0.0)
            m.string = None
            self._set_range(m, 0.0, 1.0)
        elif t == "cpu":
            proc = int(self.num(m.sec, "Processor", 0))
            cores = s.get("cpu_cores") or []
            m.value = float(cores[proc - 1]) if proc > 0 and proc <= len(cores) else float(s.get("cpu") or 0)
            m.string = None
            self._set_range(m, 0.0, 100.0)
        elif t == "physicalmemory":
            total = float(s.get("ram_total") or 0)
            used = float(s.get("ram_used") or 0)
            m.value = total if self.opt(m.sec, "Total", "0") == "1" else used
            m.string = None
            m.min, m.max = 0.0, total or 1.0
        elif t == "swapmemory":
            sw = psutil.swap_memory()
            m.value = float(sw.total) if self.opt(m.sec, "Total", "0") == "1" else float(sw.used)
            m.string = None
            m.min, m.max = 0.0, float(sw.total) or 1.0
        elif t == "freediskspace":
            drive = self.opt(m.sec, "Drive", c.disk_drive) or c.disk_drive
            if not IS_WINDOWS and not Path(drive).exists():
                drive = "/"
            if len(drive) == 2 and drive[1] == ":":
                drive += "\\"
            try:
                du = psutil.disk_usage(drive)
                total, free = float(du.total), float(du.free)
            except Exception:
                total, free = float(s.get("disk_total") or 0), float(s.get("disk_free") or 0)
            invert = self.opt(m.sec, "InvertMeasure", "0") == "1"
            if self.opt(m.sec, "Total", "0") == "1":
                m.value = total
            else:
                m.value = (total - free) if invert else free
            m.string = None
            m.min, m.max = 0.0, total or 1.0
            if self.opt(m.sec, "Label", ""):
                m.string = self.opt(m.sec, "Label", "")
        elif t in ("netin", "netout", "nettotal"):
            down, up = float(s.get("net_down") or 0), float(s.get("net_up") or 0)
            m.value = down if t == "netin" else up if t == "netout" else down + up
            m.string = None
            m.auto_max = max(m.auto_max, m.value, 1.0)
            m.min = 0.0
            m.max = self.num(m.sec, "MaxValue", 0.0) or m.auto_max
        elif t == "time":
            now = c.now
            tz = self.opt(m.sec, "TimeZone", "")
            if tz:
                try:
                    now = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=float(tz))
                except ValueError:
                    pass
            fmt = self.opt(m.sec, "Format", "%H:%M:%S") or "%H:%M:%S"
            m.string = strftime(fmt, now)
            m.value = now.hour * 3600 + now.minute * 60 + now.second + now.microsecond / 1e6
            m.min, m.max = 0.0, 86400.0
        elif t == "uptime":
            seconds = float(s.get("uptime") or 0)
            m.value = seconds
            fmt = self.opt(m.sec, "Format", "%4!i!d %3!i!:%2!02i!") or "%4!i!d %3!i!:%2!02i!"
            parts = {1: int(seconds % 60), 2: int(seconds // 60 % 60), 3: int(seconds // 3600 % 24), 4: int(seconds // 86400)}
            def _uptime_part(mm: re.Match) -> str:
                val = parts.get(int(mm.group(1)), 0)
                spec = mm.group(2)
                return f"{val:0{int(spec)}d}" if spec.startswith("0") else f"{val}"
            m.string = re.sub(r"%(\d)!(\d*)i!", _uptime_part, fmt)
            m.min, m.max = 0.0, max(seconds, 1.0)
        elif t == "string":
            m.string = self.opt(m.sec, "String", "")
            try:
                m.value = float(m.string)
            except ValueError:
                m.value = 0.0
            self._set_range(m, 0.0, 1.0)
        elif t == "loop":
            start = self.num(m.sec, "StartValue", 0)
            end = self.num(m.sec, "EndValue", 0)
            inc = self.num(m.sec, "Increment", 1)
            cur = self._loop_state.get(m.name, start - inc) + inc
            if end and ((inc > 0 and cur > end) or (inc < 0 and cur < end)):
                cur = start
            self._loop_state[m.name] = cur
            m.value = cur
            m.string = None
            self._set_range(m, min(start, end), max(start, end) or 1.0)
        elif t == "plugin":
            self._compute_plugin(m, c)
        else:
            self.mark_unsupported(f"Measure type '{m.type}' ({m.name})")
            m.value, m.string = 0.0, None
            self._set_range(m, 0.0, 1.0)

    def _compute_plugin(self, m: Measure, c: Context) -> None:
        plugin = self.opt(m.sec, "Plugin", "").lower().replace(".dll", "")
        s = c.s
        forced = c.overrides.get(m.name.lower())
        key: Optional[str] = forced if forced in SENSOR_MAX or forced in s else None

        if key is None:
            if plugin == "sysinfo":
                kind = self.opt(m.sec, "SysInfoType", "").upper()
                if kind == "COMPUTER_NAME":
                    m.string = socket.gethostname(); return
                if kind == "USER_NAME":
                    m.string = os.environ.get("USERNAME") or os.environ.get("USER", ""); return
                if kind == "OS_VERSION":
                    m.string = sys.platform; return
                if kind == "SCREEN_WIDTH":
                    m.value = c.screen[0]; m.string = None; self._set_range(m, 0, c.screen[0]); return
                if kind == "SCREEN_HEIGHT":
                    m.value = c.screen[1]; m.string = None; self._set_range(m, 0, c.screen[1]); return
                if kind == "IP_ADDRESS":
                    try:
                        m.string = socket.gethostbyname(socket.gethostname())
                    except OSError:
                        m.string = ""
                    return
                key = guess_sensor_key(kind)
            elif plugin in ("powerplugin", "power"):
                kind = self.opt(m.sec, "PowerState", "").lower()
                if kind == "percent":
                    key = "battery"
                elif kind == "aline":
                    m.value = 1.0 if s.get("plugged") else 0.0; m.string = None; self._set_range(m, 0, 1); return
            elif plugin == "usagemonitor":
                category = self.opt(m.sec, "Category", "")
                counter = self.opt(m.sec, "Counter", "")
                key = guess_sensor_key(f"{category} {counter}")
                if category.lower() == "processor" and "time" in counter.lower():
                    key = "cpu"
                if "network" in category.lower():
                    key = "net_up" if "sent" in counter.lower() else "net_down"
                if "disk" in category.lower() or "physicaldisk" in category.lower():
                    key = "disk_write" if "write" in counter.lower() else "disk_read" if "read" in counter.lower() else "disk"
            else:
                blob = " ".join([m.name, plugin] + [self.opt(m.sec, k, "") for k in
                                                    ("HWiNFOType", "Type", "SensorName", "SensorId", "Label", "Name")])
                key = guess_sensor_key(blob)
                if key:
                    self.notes.append(f"'{m.name}' ({plugin or 'plugin'}) guessed as {key}; override it in Settings if wrong.")

        if key is None:
            self.mark_unsupported(f"Plugin '{plugin or '?'}' ({m.name})")
            m.value, m.string = 0.0, None
            self._set_range(m, 0, 1)
            return
        value = s.get(key)
        m.value = float(value) if isinstance(value, (int, float)) else 0.0
        m.string = None
        if key in ("net_down", "net_up", "disk_read", "disk_write"):
            self._net_max[key] = max(self._net_max.get(key, 1.0), m.value)
            m.min, m.max = 0.0, self.num(m.sec, "MaxValue", 0.0) or self._net_max[key]
        else:
            m.min = self.num(m.sec, "MinValue", 0.0)
            m.max = self.num(m.sec, "MaxValue", float(SENSOR_MAX.get(key, 100)))

    # ------------------------------------------------------------------ meter values / text
    def _meter_measures(self, sec: Section) -> list[Measure]:
        result: list[Measure] = []
        names = [("MeasureName", None)] + [(f"MeasureName{i}", i) for i in range(2, 20)]
        for key, idx in names:
            raw = self.opt(sec, key, "")
            if not raw:
                if idx is not None:
                    break
                continue
            found = next((m for n, m in self.measures.items() if n.lower() == raw.lower()), None)
            if found is None:
                break
            result.append(found)
        return result

    def _format_for_meter(self, sec: Section, m: Measure) -> str:
        if m.is_string:
            return m.string or ""
        value = m.value
        if self.opt(sec, "Percentual", "0") == "1":
            value = m.fraction * 100.0
        value *= self.num(sec, "Scale", 1.0)
        decimals = int(self.num(sec, "NumOfDecimals", 0))
        mode = int(self.num(sec, "AutoScale", 0))
        text = autoscale(value, mode, decimals) if mode else fmt_number(value, decimals)
        if self.opt(sec, "ShowZero", "1") == "0" and value == 0:
            return ""
        return text

    def _meter_text(self, sec: Section) -> str:
        measures = self._meter_measures(sec)
        raw = sec.get("Text")
        if raw is None:
            text = "%1" if measures else ""
        else:
            text = self._expand(raw, sec.name)
        for i in range(len(measures), 0, -1):
            text = text.replace(f"%{i}", self._format_for_meter(sec, measures[i - 1]))
        text = self.opt(sec, "Prefix", "") + text + self.opt(sec, "Postfix", "") if raw is None else text
        case = self.opt(sec, "StringCase", "").lower()
        if case == "upper":
            text = text.upper()
        elif case == "lower":
            text = text.lower()
        elif case == "proper":
            text = text.title()
        return text.replace("\\n", "\n")

    def _meter_fraction(self, sec: Section, m: Optional[Measure]) -> float:
        if m is None:
            return 0.0
        value = m.value
        remainder = self.num(sec, "ValueRemainder", 0.0)
        if remainder > 0:
            value = value % remainder
            span = remainder
            return max(0.0, min(1.0, value / span))
        return m.fraction

    # ------------------------------------------------------------------ layout
    def _axis(self, value: str, prev: float, prev_size: float, default: float = 0.0) -> float:
        value = (value or "").strip()
        if not value:
            return prev if False else default
        mode = ""
        if value[-1] in "rR":
            mode = value[-1]
            value = value[:-1]
        number = self.to_num(value, 0.0)
        if mode == "r":
            return prev + number
        if mode == "R":
            return prev + prev_size + number
        return number

    def layout(self) -> tuple[float, float, float, float]:
        """Compute every meter's rectangle. Returns the skin's bounding box (x, y, w, h)."""
        self.meter_rects = {}
        self._layout: list[dict[str, Any]] = []
        px = py = pw = ph = 0.0
        min_x = min_y = 1e9
        max_x = max_y = -1e9
        measure_dummy = ImageDraw.Draw(Image.new("L", (4, 4)))
        for name, sec in self.meters:
            kind = (self.opt(sec, "Meter", "") or "").lower()
            hidden = self.opt(sec, "Hidden", "0") == "1"
            x = self._axis(self.opt(sec, "X", ""), px, pw, 0.0)
            y = self._axis(self.opt(sec, "Y", ""), py, ph, 0.0)
            w = self.num(sec, "W", 0.0)
            h = self.num(sec, "H", 0.0)
            item: dict[str, Any] = {"name": name, "sec": sec, "kind": kind, "hidden": hidden}

            if kind == "string":
                text = self._meter_text(sec)
                face = self.opt(sec, "FontFace", "Segoe UI") or "Segoe UI"
                size_pt = self.num(sec, "FontSize", 10.0)
                style = self.opt(sec, "StringStyle", "").lower()
                bold, italic = "bold" in style, "italic" in style
                font = fonts.load_font(face, size_pt * 96.0 / 72.0, bold, italic)
                lines = text.split("\n") if text else [""]
                ascent, descent = font.getmetrics()
                line_h = ascent + descent
                tw = max((measure_dummy.textlength(line, font=font) for line in lines), default=0)
                pad = [float(v) for v in (self.opt(sec, "Padding", "0,0,0,0").split(",") + ["0"] * 4)[:4]] if sec.get("Padding") else [0, 0, 0, 0]
                align = self.opt(sec, "StringAlign", "Left").lower()
                ww = w if w > 0 else tw + pad[0] + pad[2]
                hh = h if h > 0 else line_h * len(lines) + pad[1] + pad[3]
                if align.startswith("center"):
                    left = x - ww / 2
                elif align.startswith("right"):
                    left = x - ww
                else:
                    left = x
                if align.endswith("center") and align not in ("center", "left", "right"):
                    top = y - hh / 2
                elif align.endswith("bottom"):
                    top = y - hh
                else:
                    top = y
                item.update(text=text, font=font, lines=lines, line_h=line_h, ascent=ascent, align=align, pad=pad)
                rect = (left, top, ww, hh)
            elif kind in ("image", "button", "rotator"):
                img = self._load_image(sec, kind)
                item["img"] = img
                if img is not None:
                    iw, ih = img.size
                    if kind == "button":
                        ih = ih // 3 if ih >= iw else ih
                    if w <= 0 and h <= 0:
                        w, h = iw, ih
                    elif w <= 0:
                        w = h * iw / max(ih, 1)
                    elif h <= 0:
                        h = w * ih / max(iw, 1)
                rect = (x, y, w if w > 0 else 1, h if h > 0 else 1)
            elif kind == "shape":
                shapes = self._parse_shapes(sec)
                item["shapes"] = shapes
                if shapes and w <= 0 and h <= 0:
                    xs = [s["bounds"][0] for s in shapes] + [s["bounds"][2] for s in shapes]
                    ys = [s["bounds"][1] for s in shapes] + [s["bounds"][3] for s in shapes]
                    ox = min(0.0, min(xs)); oy = min(0.0, min(ys))
                    rect = (x + ox, y + oy, max(xs) - ox, max(ys) - oy)
                    item["origin"] = (x, y)
                else:
                    rect = (x, y, w if w > 0 else 1, h if h > 0 else 1)
                    item["origin"] = (x, y)
            else:
                rect = (x, y, w if w > 0 else 1, h if h > 0 else 1)

            self.meter_rects[name.lower()] = rect
            item["rect"] = rect
            self._layout.append(item)
            px, py, pw, ph = rect
            if not hidden:
                min_x, min_y = min(min_x, rect[0]), min(min_y, rect[1])
                max_x, max_y = max(max_x, rect[0] + rect[2]), max(max_y, rect[1] + rect[3])
        if min_x > max_x:
            min_x = min_y = 0.0
            max_x = max_y = 1.0
        self.bbox = (min_x, min_y, max(1.0, max_x - min_x), max(1.0, max_y - min_y))
        return self.bbox

    # ------------------------------------------------------------------ images
    def _resolve_path(self, name: str, sec: Section) -> Optional[Path]:
        name = name.strip().strip('"')
        if not name:
            return None
        name = name.replace("\\", "/")
        candidates = []
        image_path = self.opt(sec, "ImagePath", "").replace("\\", "/")
        p = Path(name)
        if p.is_absolute():
            candidates.append(p)
        else:
            if image_path:
                candidates.append(Path(image_path) / name)
                candidates.append(self.path.parent / image_path / name)
            candidates.append(self.path.parent / name)
            candidates.append(self.skins_root / self.root_config / name)
        for cand in candidates:
            if cand.is_file():
                return cand
            if not cand.suffix:
                for ext in (".png", ".jpg", ".bmp", ".gif"):
                    alt = cand.with_name(cand.name + ext)
                    if alt.is_file():
                        return alt
        return None

    def _load_image(self, sec: Section, kind: str) -> Optional[Image.Image]:
        key = {"image": "ImageName", "rotator": "ImageName", "button": "ButtonImage"}[kind]
        name = self.opt(sec, key, "")
        if not name:
            return None
        path = self._resolve_path(name, sec)
        if path is None:
            return None
        if path.suffix.lower() == ".svg":
            self.mark_unsupported(f"SVG image '{path.name}'")
            return None
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            return None
        cache_key = (str(path), stamp)
        if cache_key not in self._img_cache:
            try:
                with Image.open(path) as im:
                    self._img_cache[cache_key] = im.convert("RGBA").copy()
            except Exception:
                self._img_cache[cache_key] = None
        return self._img_cache[cache_key]

    # ------------------------------------------------------------------ shapes
    def _parse_shapes(self, sec: Section) -> list[dict[str, Any]]:
        shapes = []
        keys = ["Shape"] + [f"Shape{i}" for i in range(2, 30)]
        for key in keys:
            raw = self.opt(sec, key, "")
            if not raw:
                if key != "Shape":
                    break
                continue
            parts = [p.strip() for p in raw.split("|")]
            head = parts[0]
            kind, _, args = head.partition(" ")
            kind = kind.lower()
            nums = [self.to_num(a, 0.0) for a in re.split(r",\s*", args.strip()) if a.strip()] if args else []
            shape: dict[str, Any] = {"kind": kind, "args": nums, "fill": (255, 255, 255, 255), "stroke": (0, 0, 0, 255),
                                     "stroke_w": 1.0, "offset": (0.0, 0.0)}
            for mod in parts[1:]:
                low = mod.lower()
                if low.startswith("fill color"):
                    shape["fill"] = parse_color(mod[10:].strip(), (255, 255, 255, 255))
                elif low.startswith("fill "):
                    shape["fill"] = (255, 255, 255, 255)
                elif low.startswith("stroke color"):
                    shape["stroke"] = parse_color(mod[12:].strip(), (0, 0, 0, 255))
                elif low.startswith("strokewidth"):
                    shape["stroke_w"] = self.to_num(mod[11:].strip(), 1.0)
                elif low.startswith("offset"):
                    vals = [self.to_num(v, 0.0) for v in mod[6:].split(",")]
                    if len(vals) >= 2:
                        shape["offset"] = (vals[0], vals[1])
            ox, oy = shape["offset"]
            if kind == "rectangle" and len(nums) >= 4:
                shape["bounds"] = (nums[0] + ox, nums[1] + oy, nums[0] + nums[2] + ox, nums[1] + nums[3] + oy)
            elif kind == "ellipse" and len(nums) >= 3:
                rx = nums[2]; ry = nums[3] if len(nums) > 3 else rx
                shape["bounds"] = (nums[0] - rx + ox, nums[1] - ry + oy, nums[0] + rx + ox, nums[1] + ry + oy)
            elif kind == "line" and len(nums) >= 4:
                shape["bounds"] = (min(nums[0], nums[2]) + ox, min(nums[1], nums[3]) + oy,
                                   max(nums[0], nums[2]) + ox, max(nums[1], nums[3]) + oy)
            else:
                self.mark_unsupported(f"Shape '{kind}' ({sec.name})")
                continue
            shapes.append(shape)
        return shapes

    # ------------------------------------------------------------------ drawing
    def draw(self, scale: float, background: bool = True) -> Image.Image:
        bx, by, bw, bh = self.bbox
        width = max(1, int(math.ceil(bw * scale)))
        height = max(1, int(math.ceil(bh * scale)))
        canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        for item in self._layout:
            if item["hidden"]:
                continue
            try:
                self._draw_meter(canvas, item, bx, by, scale)
            except Exception as exc:
                self.mark_unsupported(f"Meter '{item['name']}' failed: {type(exc).__name__}")
        return canvas

    @staticmethod
    def _composite(canvas: Image.Image, layer: Image.Image, x: int, y: int) -> None:
        cw, ch = canvas.size
        lw, lh = layer.size
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(cw, x + lw), min(ch, y + lh)
        if x1 <= x0 or y1 <= y0:
            return
        part = layer.crop((x0 - x, y0 - y, x1 - x, y1 - y))
        region = canvas.crop((x0, y0, x1, y1))
        canvas.paste(Image.alpha_composite(region, part), (x0, y0))

    def _draw_meter(self, canvas: Image.Image, item: dict[str, Any], bx: float, by: float, S: float) -> None:
        sec: Section = item["sec"]
        kind: str = item["kind"]
        x, y, w, h = item["rect"]
        pad_px = int(4 * S) + 2
        lx, ly = int((x - bx) * S) - pad_px, int((y - by) * S) - pad_px
        lw, lh = int(math.ceil(w * S)) + pad_px * 2, int(math.ceil(h * S)) + pad_px * 2
        if kind in ("roundline", "rotator", "shape", "line", "histogram"):
            extra = int(max(w, h) * S * 0.6) if kind in ("roundline", "rotator") else 0
            lx -= extra; ly -= extra; lw += extra * 2; lh += extra * 2
        lw, lh = max(1, min(lw, 6000)), max(1, min(lh, 6000))
        layer = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        ox = (x - bx) * S - lx    # meter origin inside the layer
        oy = (y - by) * S - ly
        ww, hh = w * S, h * S

        self._draw_background(layer, d, sec, ox, oy, ww, hh)

        if kind == "string":
            self._draw_string(d, item, ox, oy, ww, hh, S)
        elif kind == "image":
            self._draw_image(layer, item, sec, ox, oy, ww, hh)
        elif kind == "button":
            img = item.get("img")
            if img is not None:
                frame = img.crop((0, 0, img.width, img.height // 3 if img.height >= img.width else img.height))
                layer.alpha_composite(frame.resize((max(1, int(ww)), max(1, int(hh))), Image.Resampling.LANCZOS),
                                      (max(0, int(ox)), max(0, int(oy))))
        elif kind == "bar":
            self._draw_bar(d, sec, ox, oy, ww, hh)
        elif kind == "roundline":
            self._draw_roundline(d, sec, ox, oy, ww, hh, S)
        elif kind in ("line", "histogram"):
            self._draw_graph(d, item, sec, ox, oy, ww, hh, S, kind)
        elif kind == "rotator":
            self._draw_rotator(layer, item, sec, ox, oy, ww, hh)
        elif kind == "shape":
            self._draw_shapes(d, item, ox, oy, S, bx, by, x, y, lx, ly)
        elif kind == "bitmap":
            self.mark_unsupported(f"Bitmap meter ({item['name']})")
        else:
            self.mark_unsupported(f"Meter type '{kind}' ({item['name']})")

        alpha = self.num(sec, "TransformationMatrix", 0)  # reserved; no per-meter alpha in Rainmeter
        _ = alpha
        self._composite(canvas, layer, lx, ly)

    # --- pieces
    def _draw_background(self, layer, d, sec, ox, oy, ww, hh) -> None:
        solid = self.opt(sec, "SolidColor", "")
        if not solid:
            return
        c1 = parse_color(solid, (0, 0, 0, 0))
        c2_text = self.opt(sec, "SolidColor2", "")
        box = (int(ox), int(oy), int(ox + ww), int(oy + hh))
        if box[2] <= box[0] or box[3] <= box[1]:
            return
        if not c2_text:
            d.rectangle((box[0], box[1], box[2] - 1, box[3] - 1), fill=c1)
            return
        c2 = parse_color(c2_text, c1)
        angle = math.radians(self.num(sec, "GradientAngle", 0.0))
        gw, gh = box[2] - box[0], box[3] - box[1]
        yy, xx = np.mgrid[0:gh, 0:gw].astype(np.float32)
        proj = (xx - gw / 2) * math.cos(angle) + (yy - gh / 2) * math.sin(angle)
        span = abs(gw * math.cos(angle)) + abs(gh * math.sin(angle)) or 1.0
        t = np.clip(proj / span + 0.5, 0, 1)[..., None]
        arr = (np.array(c1, np.float32) * (1 - t) + np.array(c2, np.float32) * t).astype(np.uint8)
        layer.paste(Image.fromarray(arr, "RGBA"), (box[0], box[1]))

    def _draw_string(self, d, item, ox, oy, ww, hh, S) -> None:
        sec: Section = item["sec"]
        font0: ImageFont.FreeTypeFont = item["font"]
        face = self.opt(sec, "FontFace", "Segoe UI") or "Segoe UI"
        size_pt = self.num(sec, "FontSize", 10.0)
        style = self.opt(sec, "StringStyle", "").lower()
        font = fonts.load_font(face, size_pt * 96.0 / 72.0 * S, "bold" in style, "italic" in style)
        color = parse_color(self.opt(sec, "FontColor", ""), (0, 0, 0, 255))
        effect = self.opt(sec, "StringEffect", "None").lower()
        effect_color = parse_color(self.opt(sec, "FontEffectColor", ""), (0, 0, 0, 255))
        ascent, descent = font.getmetrics()
        line_h = ascent + descent
        pad = item["pad"]
        align = item["align"]
        lines = item["lines"]
        for i, line in enumerate(lines):
            ty = oy + pad[1] * S + i * line_h
            if align.startswith("center"):
                tx, anchor = ox + ww / 2, "ma"
            elif align.startswith("right"):
                tx, anchor = ox + ww - pad[2] * S, "ra"
            else:
                tx, anchor = ox + pad[0] * S, "la"
            if effect == "shadow":
                d.text((tx + S, ty + S), line, font=font, fill=effect_color, anchor=anchor)
            elif effect == "border":
                for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    d.text((tx + dx * S, ty + dy * S), line, font=font, fill=effect_color, anchor=anchor)
            d.text((tx, ty), line, font=font, fill=color, anchor=anchor)

    def _draw_image(self, layer, item, sec, ox, oy, ww, hh) -> None:
        img: Optional[Image.Image] = item.get("img")
        if img is None:
            return
        img = img.copy()
        crop = self.opt(sec, "ImageCrop", "")
        if crop:
            vals = [int(self.to_num(v)) for v in crop.split(",")[:4]]
            if len(vals) == 4 and vals[2] > 0 and vals[3] > 0:
                img = img.crop((vals[0], vals[1], vals[0] + vals[2], vals[1] + vals[3]))
        if self.opt(sec, "Greyscale", "0") == "1":
            grey = img.convert("L")
            img = Image.merge("RGBA", (grey, grey, grey, img.split()[3]))
        tint = self.opt(sec, "ImageTint", "")
        if tint:
            r, g, b, a = parse_color(tint, (255, 255, 255, 255))
            arr = np.asarray(img, dtype=np.float32)
            arr[..., 0] *= r / 255.0; arr[..., 1] *= g / 255.0; arr[..., 2] *= b / 255.0; arr[..., 3] *= a / 255.0
            img = Image.fromarray(arr.astype(np.uint8), "RGBA")
        alpha = self.num(sec, "ImageAlpha", 255)
        if alpha < 255:
            ch = list(img.split())
            ch[3] = ch[3].point(lambda v: int(v * alpha / 255))
            img = Image.merge("RGBA", ch)
        rot = self.num(sec, "ImageRotate", 0.0)
        flip = self.opt(sec, "ImageFlip", "None").lower()
        if flip in ("horizontal", "both"):
            img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        if flip in ("vertical", "both"):
            img = img.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        target = (max(1, int(round(ww))), max(1, int(round(hh))))
        pres = int(self.num(sec, "PreserveAspectRatio", 0))
        if pres == 1:
            scale = min(target[0] / img.width, target[1] / img.height)
            img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), Image.Resampling.LANCZOS)
        elif pres == 2:
            scale = max(target[0] / img.width, target[1] / img.height)
            img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), Image.Resampling.LANCZOS)
            left, top = (img.width - target[0]) // 2, (img.height - target[1]) // 2
            img = img.crop((left, top, left + target[0], top + target[1]))
        else:
            img = img.resize(target, Image.Resampling.LANCZOS)
        if rot:
            img = img.rotate(-math.degrees(rot), Image.Resampling.BICUBIC, expand=True)
        px, py = int(ox - (img.width - target[0]) / 2), int(oy - (img.height - target[1]) / 2)
        if px < 0 or py < 0:
            canvas_part = Image.new("RGBA", layer.size, (0, 0, 0, 0))
            canvas_part.paste(img, (px, py))
            layer.alpha_composite(canvas_part)
        else:
            layer.alpha_composite(img, (px, py)) if px + img.width <= layer.width and py + img.height <= layer.height \
                else layer.paste(img, (px, py), img)

    def _first_measure(self, sec: Section) -> Optional[Measure]:
        found = self._meter_measures(sec)
        return found[0] if found else None

    def _draw_bar(self, d, sec, ox, oy, ww, hh) -> None:
        frac = self._meter_fraction(sec, self._first_measure(sec))
        color = parse_color(self.opt(sec, "BarColor", ""), (0, 255, 0, 255))
        horizontal = self.opt(sec, "BarOrientation", "Vertical").lower() == "horizontal"
        flip = self.opt(sec, "Flip", "0") == "1"
        if horizontal:
            length = ww * frac
            x0 = ox + ww - length if flip else ox
            box = (x0, oy, x0 + length, oy + hh)
        else:
            length = hh * frac
            y0 = oy if flip else oy + hh - length
            box = (ox, y0, ox + ww, y0 + length)
        if box[2] - box[0] >= 0.5 and box[3] - box[1] >= 0.5:
            d.rectangle((box[0], box[1], box[2] - 1, box[3] - 1), fill=color)

    def _draw_roundline(self, d, sec, ox, oy, ww, hh, S) -> None:
        m = self._first_measure(sec)
        frac = self._meter_fraction(sec, m)
        start = self.num(sec, "StartAngle", 0.0)
        rotation = self.num(sec, "RotationAngle", 6.28318)
        length = self.num(sec, "LineLength", 0.0) * S or min(ww, hh) / 2
        line_start = self.num(sec, "LineStart", 0.0) * S
        width = max(1.0, self.num(sec, "LineWidth", 1.0) * S)
        color = parse_color(self.opt(sec, "LineColor", ""), (255, 255, 255, 255))
        cx, cy = ox + ww / 2, oy + hh / 2
        angle = start + rotation * frac
        if self.opt(sec, "Solid", "0") == "1":
            steps = max(2, int(abs(rotation * frac) * 40) + 2)
            pts = [(cx + line_start * math.cos(start), cy + line_start * math.sin(start))] if line_start else [(cx, cy)]
            for i in range(steps + 1):
                a = start + rotation * frac * i / steps
                pts.append((cx + length * math.cos(a), cy + length * math.sin(a)))
            if line_start:
                for i in range(steps, -1, -1):
                    a = start + rotation * frac * i / steps
                    pts.append((cx + line_start * math.cos(a), cy + line_start * math.sin(a)))
            if len(pts) >= 3:
                d.polygon(pts, fill=color)
        else:
            p0 = (cx + line_start * math.cos(angle), cy + line_start * math.sin(angle))
            p1 = (cx + length * math.cos(angle), cy + length * math.sin(angle))
            d.line([p0, p1], fill=color, width=int(round(width)))

    def _draw_graph(self, d, item, sec, ox, oy, ww, hh, S, kind) -> None:
        measures = self._meter_measures(sec)
        if not measures:
            return
        n = max(2, int(item["rect"][2]))
        auto = self.opt(sec, "AutoScale", "0") == "1"
        flip = self.opt(sec, "Flip", "0") == "1"
        right_start = self.opt(sec, "GraphStart", "Right").lower() == "right"
        for idx, m in enumerate(measures[:3]):
            key = f"{item['name']}#{idx}"
            hist = self._hist.setdefault(key, deque(maxlen=n))
            if hist.maxlen != n:
                hist = self._hist[key] = deque(hist, maxlen=n)
            hist.append(m.value if auto else m.fraction * (m.max - m.min) + m.min)
            top = max(hist) if auto and max(hist) > 0 else (m.max if m.max else 1.0)
            values = [max(0.0, min(1.0, (v - m.min) / ((top - m.min) or 1.0))) for v in hist]
            if not right_start:
                values = values[::-1]
            px = ww / n
            if kind == "histogram":
                colors = [parse_color(self.opt(sec, "PrimaryColor", ""), (0, 255, 0, 255)),
                          parse_color(self.opt(sec, "SecondaryColor", ""), (255, 0, 0, 255))]
                col = colors[min(idx, 1)]
                for i, v in enumerate(values):
                    xi = ox + ww - (len(values) - i) * px if right_start else ox + i * px
                    bar_h = hh * v
                    if bar_h < 0.5:
                        continue
                    yy0 = oy if flip else oy + hh - bar_h
                    d.rectangle((xi, yy0, xi + max(px - 0.01, 1), yy0 + bar_h), fill=col)
            else:
                lc = parse_color(self.opt(sec, "LineColor" if idx == 0 else f"LineColor{idx + 1}", ""), (255, 255, 255, 255))
                width = max(1, int(round(self.num(sec, "LineWidth", 1.0) * S)))
                pts = []
                for i, v in enumerate(values):
                    xi = ox + ww - (len(values) - 1 - i) * px if right_start else ox + i * px
                    yi = oy + (hh * v if flip else hh * (1 - v))
                    pts.append((xi, yi))
                if len(pts) >= 2:
                    d.line(pts, fill=lc, width=width, joint="curve")

    def _draw_rotator(self, layer, item, sec, ox, oy, ww, hh) -> None:
        img: Optional[Image.Image] = item.get("img")
        if img is None:
            return
        frac = self._meter_fraction(sec, self._first_measure(sec))
        start = self.num(sec, "StartAngle", 0.0)
        rotation = self.num(sec, "RotationAngle", 6.28318)
        off_x, off_y = self.num(sec, "OffsetX", img.width / 2), self.num(sec, "OffsetY", img.height / 2)
        angle = start + rotation * frac
        sx = ww / max(item["img"].width, 1)
        sy = hh / max(item["img"].height, 1)
        scaled = img.resize((max(1, int(img.width * sx)), max(1, int(img.height * sy))), Image.Resampling.LANCZOS)
        px, py = off_x * sx, off_y * sy
        pad = int(math.hypot(scaled.width, scaled.height))
        big = Image.new("RGBA", (pad * 2, pad * 2), (0, 0, 0, 0))
        big.paste(scaled, (pad - int(px), pad - int(py)))
        big = big.rotate(-math.degrees(angle), Image.Resampling.BICUBIC, center=(pad, pad))
        target = (int(ox + ww / 2) - pad, int(oy + hh / 2) - pad)
        tmp = Image.new("RGBA", layer.size, (0, 0, 0, 0))
        tmp.paste(big, target)
        layer.alpha_composite(tmp)

    def _draw_shapes(self, d, item, ox, oy, S, bx, by, x, y, lx, ly) -> None:
        origin = item.get("origin", (x, y))
        base_x = (origin[0] - bx) * S - lx
        base_y = (origin[1] - by) * S - ly
        for sh in item.get("shapes", []):
            a = sh["args"]; (offx, offy) = sh["offset"]
            fill = sh["fill"] if sh["fill"][3] else None
            stroke_w = sh["stroke_w"] * S
            outline = sh["stroke"] if stroke_w > 0 else None
            if sh["kind"] == "rectangle":
                x0 = base_x + (a[0] + offx) * S; y0 = base_y + (a[1] + offy) * S
                box = (x0, y0, x0 + a[2] * S, y0 + a[3] * S)
                radius = (a[4] if len(a) > 4 else 0) * S
                if radius > 0:
                    d.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=int(round(stroke_w)))
                else:
                    d.rectangle(box, fill=fill, outline=outline, width=int(round(stroke_w)))
            elif sh["kind"] == "ellipse":
                rx = a[2]; ry = a[3] if len(a) > 3 else rx
                cx = base_x + (a[0] + offx) * S; cy = base_y + (a[1] + offy) * S
                d.ellipse((cx - rx * S, cy - ry * S, cx + rx * S, cy + ry * S), fill=fill, outline=outline, width=int(round(stroke_w)))
            elif sh["kind"] == "line":
                d.line([(base_x + (a[0] + offx) * S, base_y + (a[1] + offy) * S),
                        (base_x + (a[2] + offx) * S, base_y + (a[3] + offy) * S)], fill=sh["stroke"], width=max(1, int(round(stroke_w))))


# ---------------------------------------------------------------------------- Rainmeter.ini discovery
def find_rainmeter_paths(override_settings: str = "", override_skins: str = "") -> tuple[Optional[Path], Optional[Path]]:
    """Return (Rainmeter.ini, Skins folder)."""
    settings: Optional[Path] = Path(override_settings) if override_settings else None
    if settings is None or not settings.is_file():
        settings = None
        appdata = os.environ.get("APPDATA")
        for cand in ([Path(appdata) / "Rainmeter" / "Rainmeter.ini"] if appdata else []) + \
                    [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Rainmeter" / "Rainmeter.ini"]:
            if cand.is_file():
                settings = cand
                break
    skins: Optional[Path] = Path(override_skins) if override_skins else None
    if skins is None or not skins.is_dir():
        skins = None
        if settings is not None:
            from .rm_ini import parse_text, read_text
            for sec, key, value in parse_text(read_text(settings)):
                if sec.lower() == "rainmeter" and key.lower() == "skinpath" and Path(value).is_dir():
                    skins = Path(value)
                    break
        if skins is None:
            docs = [Path.home() / "Documents" / "Rainmeter" / "Skins"]
            userprofile = os.environ.get("USERPROFILE")
            if userprofile:
                docs.insert(0, Path(userprofile) / "Documents" / "Rainmeter" / "Skins")
                docs.insert(1, Path(userprofile) / "OneDrive" / "Documents" / "Rainmeter" / "Skins")
            skins = next((p for p in docs if p.is_dir()), None)
    return settings, skins


class ActiveSkin:
    def __init__(self, config: str, ini_file: Path, window_x: str, window_y: str, alpha: int) -> None:
        self.config = config
        self.ini_file = ini_file
        self.window_x = window_x
        self.window_y = window_y
        self.alpha = alpha

    @property
    def label(self) -> str:
        return f"{self.config}\\{self.ini_file.name}"


def list_active_skins(settings: Path, skins: Path) -> tuple[list[ActiveSkin], dict[str, str]]:
    """Skins that are loaded (Active>0) in Rainmeter.ini, plus the global [Variables]."""
    from .rm_ini import parse_text, read_text
    rows = parse_text(read_text(settings))
    sections: "OrderedDict[str, dict[str, str]]" = OrderedDict()
    for sec, key, value in rows:
        sections.setdefault(sec, OrderedDict())
        if key:
            sections[sec][key.lower()] = value
    global_vars = {k: v for k, v in sections.get("Variables", {}).items()}
    result: list[ActiveSkin] = []
    for name, opts in sections.items():
        if name.lower() in ("rainmeter", "variables", "illustro", "") and "active" not in opts:
            continue
        try:
            active = int(opts.get("active", "0") or 0)
        except ValueError:
            continue
        if active <= 0:
            continue
        folder = skins / name.replace("\\", os.sep)
        if not folder.is_dir():
            continue
        inis = sorted((p for p in folder.glob("*.ini")), key=lambda p: p.name.lower())
        if not inis:
            continue
        ini = inis[min(active, len(inis)) - 1]
        try:
            alpha = int(opts.get("alphavalue", "255") or 255)
        except ValueError:
            alpha = 255
        result.append(ActiveSkin(name, ini, opts.get("windowx", "0"), opts.get("windowy", "0"), alpha))
    return result, global_vars


def list_all_skin_inis(skins: Path, limit: int = 400) -> list[Path]:
    found: list[Path] = []
    for ini in skins.rglob("*.ini"):
        if "@Resources" in ini.parts or ini.name.lower() in ("rainmeter.ini",):
            continue
        found.append(ini)
        if len(found) >= limit:
            break
    return sorted(found)
