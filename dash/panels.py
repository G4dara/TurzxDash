"""The built-in dashboard: clock/date header plus metric cards, drawn over the wallpaper still."""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Callable, Optional

from PIL import Image, ImageDraw, ImageFilter

from . import fonts
from .themes import hex_to_rgb

SS = 2  # supersampling factor


def _rgba(color, alpha: Optional[int] = None) -> tuple[int, int, int, int]:
    if isinstance(color, str):
        r, g, b = hex_to_rgb(color)
        return r, g, b, 255 if alpha is None else alpha
    c = list(color) + [255] * (4 - len(color))
    return int(c[0]), int(c[1]), int(c[2]), int(c[3] if alpha is None else alpha)


def _lerp(a, b, t: float):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def human_rate(bps: Optional[float]) -> str:
    if bps is None:
        return "--"
    value = float(bps)
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if value < 1000 or unit == "GB/s":
            return f"{value:.0f} {unit}" if value >= 100 or unit == "B/s" else f"{value:.1f} {unit}"
        value /= 1024
    return "--"


def human_bytes(n: Optional[float]) -> str:
    if n is None:
        return "--"
    value = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f}{unit}" if value >= 100 else f"{value:.1f}{unit}"
        value /= 1024
    return "--"


def human_uptime(seconds: Optional[float]) -> str:
    if seconds is None:
        return "--"
    s = int(seconds)
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    return f"{d}d {h}h" if d else f"{h}h {m}m"


class PanelRenderer:
    def __init__(self) -> None:
        self._font_cache: dict[tuple, Any] = {}

    # ------------------------------------------------------------------ fonts
    def font(self, theme: dict, size: float, bold: bool = False):
        key = (theme["font"], round(size), bold)
        f = self._font_cache.get(key)
        if f is None:
            f = fonts.load_font(theme["font"], size * SS, bold)
            self._font_cache[key] = f
        return f

    @staticmethod
    def _blend(big: Image.Image, bounds, draw_fn) -> None:
        """Draw translucent shapes properly: onto a transparent layer, then alpha-composite."""
        x0, y0, x1, y1 = [int(v) for v in bounds]
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(big.width, x1), min(big.height, y1)
        if x1 <= x0 or y1 <= y0:
            return
        layer = Image.new("RGBA", (x1 - x0, y1 - y0), (0, 0, 0, 0))
        draw_fn(ImageDraw.Draw(layer), x0, y0)
        big.paste(Image.alpha_composite(big.crop((x0, y0, x1, y1)), layer), (x0, y0))

    # ------------------------------------------------------------------ main
    def render(
        self,
        size: tuple[int, int],
        background: Image.Image,
        theme: dict[str, Any],
        panels: dict[str, bool],
        sensors: dict[str, Any],
        history: Callable[[str], list[float]],
        clock_cfg: dict[str, Any],
        now: Optional[datetime] = None,
    ) -> Image.Image:
        now = now or datetime.now()
        W, H = size
        big = background.convert("RGB").resize((W * SS, H * SS), Image.Resampling.BILINEAR).convert("RGBA")
        blur_radius = float(theme.get("glass_blur", 0)) * SS
        blurred = big.filter(ImageFilter.GaussianBlur(blur_radius)) if blur_radius > 0 else None

        margin = 8
        gap = 6
        y = margin
        show_clock = bool(panels.get("clock")) or bool(panels.get("date"))
        landscape = W >= H
        if show_clock:
            header_h = (84 if landscape else 96) * (1.0 if panels.get("clock") else 0.55)
            if panels.get("clock") and not panels.get("date"):
                header_h = 66 if landscape else 76
            rect = (margin, y, W - margin, y + header_h)
            self._card(big, blurred, rect, theme)
            self._header(big, rect, theme, panels, clock_cfg, now, sensors)
            y += header_h + gap

        cards = [k for k in ("cpu", "gpu", "ram", "disk", "net", "temps", "uptime", "battery") if panels.get(k)]
        if cards:
            area = (margin, y, W - margin, H - margin)
            rects = self._grid(area, len(cards), gap)
            for key, rect in zip(cards, rects):
                self._card(big, blurred, rect, theme)
                self._metric(big, rect, key, theme, sensors, history)

        return big.convert("RGB").resize((W, H), Image.Resampling.LANCZOS)

    # ------------------------------------------------------------------ geometry
    @staticmethod
    def _grid(area, n: int, gap: float):
        x0, y0, x1, y1 = area
        w, h = x1 - x0, y1 - y0
        best, best_score = (1, n), 1e9
        for cols in range(1, n + 1):
            rows = math.ceil(n / cols)
            cw = (w - gap * (cols - 1)) / cols
            ch = (h - gap * (rows - 1)) / rows
            if cw <= 20 or ch <= 20:
                continue
            score = abs(math.log(cw / ch / 1.15)) + 0.02 * (cols * rows - n)
            if score < best_score:
                best, best_score = (cols, rows), score
        cols, rows = best
        cw = (w - gap * (cols - 1)) / cols
        ch = (h - gap * (rows - 1)) / rows
        rects = []
        for i in range(n):
            r, c = divmod(i, cols)
            in_row = cols if (r < rows - 1 or n % cols == 0) else n % cols
            row_w = (w - gap * (in_row - 1)) / in_row   # last row stretches to fill
            cx = x0 + c * (row_w + gap)
            cy = y0 + r * (ch + gap)
            rects.append((cx, cy, cx + row_w, cy + ch))
        return rects

    # ------------------------------------------------------------------ cards
    def _card(self, big: Image.Image, blurred: Optional[Image.Image], rect, theme) -> None:
        x0, y0, x1, y1 = [int(v * SS) for v in rect]
        w, h = x1 - x0, y1 - y0
        if w <= 2 or h <= 2:
            return
        radius = int(theme["card_radius"] * SS)
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
        if blurred is not None:
            big.paste(blurred.crop((x0, y0, x1, y1)), (x0, y0), mask)
        tint = Image.new("RGBA", (w, h), _rgba(theme["card"]))
        region = big.crop((x0, y0, x1, y1))
        comp = Image.alpha_composite(region, tint)
        big.paste(comp, (x0, y0), mask)
        border = _rgba(theme["card_border"])
        if border[3] > 0:
            self._blend(big, (x0, y0, x1, y1), lambda dd, ox, oy: dd.rounded_rectangle(
                (0, 0, w - 1, h - 1), radius=radius, outline=border, width=SS))

    # ------------------------------------------------------------------ header
    def _header(self, big, rect, theme, panels, clock_cfg, now: datetime, sensors) -> None:
        d = ImageDraw.Draw(big)
        x0, y0, x1, y1 = [v * SS for v in rect]
        h = (y1 - y0) / SS
        text = _rgba(theme["text"])
        sub = _rgba(theme["subtext"])
        accent = _rgba(theme["accent"])
        pad = 12 * SS
        narrow = (x1 - x0) / SS < 300
        if panels.get("clock"):
            if clock_cfg.get("hour24", True):
                t = now.strftime("%H:%M")
                ampm = ""
            else:
                t = now.strftime("%I:%M").lstrip("0")
                ampm = now.strftime("%p")
            size = min(h * (0.78 if panels.get("date") else 0.7), 64) * theme.get("clock_scale", 1.0)
            if narrow:
                size = min(size, ((x1 - x0) / SS - 24) / 3.1)
            f = self.font(theme, size, bool(theme.get("clock_bold", True)))
            ty = y0 + (y1 - y0) / 2 - (h * 0.10 * SS if panels.get("date") else 0)
            d.text((x0 + pad, ty), t, font=f, fill=text, anchor="lm")
            tw = d.textlength(t, font=f)
            tail = ""
            if clock_cfg.get("seconds"):
                tail = now.strftime(":%S")
            if ampm:
                tail += (" " if tail else "") + ampm
            if tail:
                f2 = self.font(theme, size * 0.38, True)
                d.text((x0 + pad + tw + 4 * SS, ty + size * 0.18 * SS), tail, font=f2, fill=accent, anchor="lm")
        if panels.get("date"):
            fmt = clock_cfg.get("date_format", "%A, %d %B %Y")
            try:
                date_text = now.strftime(fmt)
            except ValueError:
                date_text = now.strftime("%A, %d %B %Y")
            if theme.get("uppercase_labels"):
                date_text = date_text.upper() if len(date_text) < 22 else date_text
            f = self.font(theme, min(h * 0.20, 15), False)
            if panels.get("clock"):
                d.text((x0 + pad, y1 - 14 * SS), date_text, font=f, fill=sub, anchor="lm")
            else:
                d.text(((x0 + x1) / 2, (y0 + y1) / 2), date_text, font=self.font(theme, min(h * 0.45, 22), True), fill=text, anchor="mm")
        # right side: small accent block with weekday / day number
        if panels.get("clock") and panels.get("date") and not narrow:
            f_big = self.font(theme, min(h * 0.50, 40), True)
            d.text((x1 - pad, y0 + (y1 - y0) * 0.42), now.strftime("%d"), font=f_big, fill=accent, anchor="rm")
            f_small = self.font(theme, 11, True)
            d.text((x1 - pad, y0 + (y1 - y0) * 0.78), now.strftime("%b").upper(), font=f_small, fill=sub, anchor="rm")

    # ------------------------------------------------------------------ metrics
    def _metric(self, big, rect, key: str, theme, s: dict[str, Any], hist) -> None:
        d = ImageDraw.Draw(big)
        x0, y0, x1, y1 = [v * SS for v in rect]
        w, h = (x1 - x0) / SS, (y1 - y0) / SS
        label_case = (lambda t: t.upper()) if theme.get("uppercase_labels") else (lambda t: t)
        style = theme.get("style", "ring")
        accent, accent2, warn = _rgba(theme["accent"]), _rgba(theme["accent2"]), _rgba(theme["warn"])
        text, sub = _rgba(theme["text"]), _rgba(theme["subtext"])

        title, pct, value_text, detail, series = self._metric_data(key, s, hist)
        if key in ("net",):
            self._net_card(big, d, (x0, y0, x1, y1), w, h, theme, s, hist, label_case("Network"))
            return
        if key == "temps":
            self._temps_card(d, (x0, y0, x1, y1), w, h, theme, s, label_case("Temps"))
            return
        if key == "uptime":
            self._text_card(d, (x0, y0, x1, y1), w, h, theme, label_case("Uptime"), value_text, detail)
            return

        color = warn if (pct is not None and pct >= 90) else _lerp(accent, accent2, (pct or 0) / 100.0) + (255,)
        title = label_case(title)

        if style == "bar" or (style == "text" and False):
            pad = 10 * SS
            d.text((x0 + pad, y0 + 14 * SS), title, font=self.font(theme, 11, True), fill=sub, anchor="lm")
            d.text((x1 - pad, y0 + 14 * SS), value_text, font=self.font(theme, min(h * 0.26, 24), True), fill=text, anchor="rm")
            by = y0 + h * 0.55 * SS
            bh = max(6, h * 0.12) * SS
            self._blend(big, (x0 + pad, by, x1 - pad, by + bh + 1), lambda dd, ox, oy: dd.rounded_rectangle(
                (0, 0, x1 - pad - (x0 + pad) - 1, bh), radius=bh / 2, fill=(255, 255, 255, 38)))
            if pct is not None:
                fill_w = (x1 - x0 - 2 * pad) * max(0.0, min(1.0, pct / 100.0))
                if fill_w > bh:
                    d.rounded_rectangle((x0 + pad, by, x0 + pad + fill_w, by + bh), radius=bh / 2, fill=color)
            if detail:
                d.text((x0 + pad, y1 - 12 * SS), detail, font=self.font(theme, 10), fill=sub, anchor="lm")
        elif style == "spark":
            pad = 10 * SS
            d.text((x0 + pad, y0 + 14 * SS), title, font=self.font(theme, 11, True), fill=sub, anchor="lm")
            d.text((x1 - pad, y0 + 14 * SS), value_text, font=self.font(theme, min(h * 0.22, 20), True), fill=color, anchor="rm")
            gx0, gx1 = x0 + pad, x1 - pad
            gy0, gy1 = y0 + 30 * SS, y1 - (24 if detail else 10) * SS
            self._sparkline(big, (gx0, gy0, gx1, gy1), series, color, 100.0 if pct is not None else None)
            if detail:
                d.text((x0 + pad, y1 - 12 * SS), detail, font=self.font(theme, 10), fill=sub, anchor="lm")
        elif style == "text":
            pad = 10 * SS
            f = self.font(theme, min(11.5, h * 0.17), False)
            d.text((x0 + pad, y0 + 14 * SS), f"> {title}", font=f, fill=sub, anchor="lm")
            d.text((x0 + pad, y0 + h * 0.46 * SS), value_text, font=self.font(theme, min(h * 0.30, 28), True), fill=color, anchor="lm")
            cells = 12
            filled = int(round(cells * (pct or 0) / 100.0))
            d.text((x0 + pad, y0 + h * 0.74 * SS), "[" + "#" * filled + "." * (cells - filled) + "]", font=f, fill=color, anchor="lm")
            if detail:
                d.text((x0 + pad, y1 - 11 * SS), detail, font=self.font(theme, 9.5), fill=sub, anchor="lm")
        else:  # ring
            d.text(((x0 + x1) / 2, y0 + 12 * SS), title, font=self.font(theme, 11, True), fill=sub, anchor="mm")
            avail_h = h - 24 - (12 if detail else 0)
            diameter = max(20.0, min(w - 16, avail_h)) * SS
            cx = (x0 + x1) / 2
            cy = y0 + 22 * SS + diameter / 2
            thickness = max(4, diameter / SS * 0.11) * SS
            box = (cx - diameter / 2, cy - diameter / 2, cx + diameter / 2, cy + diameter / 2)
            self._blend(big, (box[0] - 2, box[1] - 2, box[2] + 2, box[3] + 2), lambda dd, ox, oy: dd.arc(
                (box[0] - ox, box[1] - oy, box[2] - ox, box[3] - oy), 135, 405, fill=(255, 255, 255, 40), width=int(thickness)))
            if pct is not None and pct > 0:
                end = 135 + 270 * max(0.01, min(1.0, pct / 100.0))
                d.arc(box, 135, end, fill=color, width=int(thickness))
            d.text((cx, cy), value_text, font=self.font(theme, min(diameter / SS * 0.30, 26), True), fill=text, anchor="mm")
            if detail:
                d.text((cx, y1 - 10 * SS), detail, font=self.font(theme, 10), fill=sub, anchor="mm")

    def _metric_data(self, key: str, s: dict[str, Any], hist):
        def pct_text(v):
            return "--" if v is None else f"{v:.0f}%"
        if key == "cpu":
            t = s.get("cpu_temp"); clk = s.get("cpu_clock")
            bits = [f"{t:.0f}°C" if t is not None else None, f"{clk / 1000:.1f} GHz" if clk else None]
            return "CPU", s.get("cpu"), pct_text(s.get("cpu")), "  ".join(b for b in bits if b), hist("cpu")
        if key == "gpu":
            t = s.get("gpu_temp"); mem = s.get("gpu_mem_used"); tot = s.get("gpu_mem_total")
            bits = [f"{t:.0f}°C" if t is not None else None,
                    f"{human_bytes(mem)}/{human_bytes(tot)}" if mem and tot else None]
            return "GPU", s.get("gpu"), pct_text(s.get("gpu")), "  ".join(b for b in bits if b), hist("gpu")
        if key == "ram":
            used, total = s.get("ram_used"), s.get("ram_total")
            return "RAM", s.get("ram"), pct_text(s.get("ram")), f"{human_bytes(used)} / {human_bytes(total)}" if total else "", hist("ram")
        if key == "disk":
            used, total = s.get("disk_used"), s.get("disk_total")
            return "DISK", s.get("disk"), pct_text(s.get("disk")), f"{human_bytes(used)} / {human_bytes(total)}" if total else "", hist("disk_read")
        if key == "battery":
            b = s.get("battery")
            plug = "charging" if s.get("plugged") else "on battery"
            return "BATTERY", b, pct_text(b), plug if b is not None else "no battery", []
        if key == "uptime":
            return "UPTIME", None, human_uptime(s.get("uptime")), "since boot", []
        return key.upper(), None, "--", "", []

    def _fit_font(self, d, theme, base: float, bold: bool, rows: list[str], max_px: float):
        """Largest font (<= base) at which the widest row still fits in max_px."""
        size = base
        while size > 7:
            f = self.font(theme, size, bold)
            if max(d.textlength(r, font=f) for r in rows) <= max_px:
                return f
            size -= 0.5
        return self.font(theme, 7, bold)

    # --- special cards
    def _text_card(self, d, box, w, h, theme, title, value, detail) -> None:
        x0, y0, x1, y1 = box
        d.text(((x0 + x1) / 2, y0 + 12 * SS), title, font=self.font(theme, 11, True), fill=_rgba(theme["subtext"]), anchor="mm")
        d.text(((x0 + x1) / 2, (y0 + y1) / 2 + 2 * SS), value, font=self.font(theme, min(h * 0.32, 26), True), fill=_rgba(theme["text"]), anchor="mm")
        if detail:
            d.text(((x0 + x1) / 2, y1 - 10 * SS), detail, font=self.font(theme, 10), fill=_rgba(theme["subtext"]), anchor="mm")

    def _net_card(self, big, d, box, w, h, theme, s, hist, title) -> None:
        x0, y0, x1, y1 = box
        pad = 10 * SS
        accent, accent2 = _rgba(theme["accent"]), _rgba(theme["accent2"])
        d.text((x0 + pad, y0 + 13 * SS), title, font=self.font(theme, 11, True), fill=_rgba(theme["subtext"]), anchor="lm")
        rows = [("↓", s.get("net_down"), accent), ("↑", s.get("net_up"), accent2)]
        f = self._fit_font(d, theme, min(h * 0.17, 15), True, [f"{a}  {human_rate(v)}" for a, v, _ in rows], (x1 - x0) - 2 * pad)
        for i, (arrow, val, col) in enumerate(rows):
            yy = y0 + (h * (0.38 + 0.22 * i)) * SS
            d.text((x0 + pad, yy), arrow, font=f, fill=col, anchor="lm")
            d.text((x1 - pad, yy), human_rate(val), font=f, fill=_rgba(theme["text"]), anchor="rm")
        series = hist("net_down")
        if series and h > 70:
            self._sparkline(big, (x0 + pad, y0 + h * 0.74 * SS, x1 - pad, y1 - 8 * SS), series, accent, None)

    def _temps_card(self, d, box, w, h, theme, s, title) -> None:
        x0, y0, x1, y1 = box
        pad = 10 * SS
        d.text((x0 + pad, y0 + 13 * SS), title, font=self.font(theme, 11, True), fill=_rgba(theme["subtext"]), anchor="lm")
        rows = [("CPU", s.get("cpu_temp"), "°C"), ("GPU", s.get("gpu_temp"), "°C"), ("FAN", s.get("fan"), " rpm")]
        texts = [(label, "--" if val is None else f"{val:.0f}{unit}") for label, val, unit in rows]
        f = self._fit_font(d, theme, min(h * 0.16, 14), True, [f"{a}  {b}" for a, b in texts], (x1 - x0) - 2 * pad)
        shown = 0
        for (label, val, unit), (_, txt) in zip(rows, texts):
            yy = y0 + (h * (0.36 + 0.2 * shown)) * SS
            if yy > y1 - 8 * SS:
                break
            hot = val is not None and unit == "°C" and val >= 85
            d.text((x0 + pad, yy), label, font=f, fill=_rgba(theme["subtext"]), anchor="lm")
            d.text((x1 - pad, yy), txt, font=f, fill=_rgba(theme["warn"]) if hot else _rgba(theme["text"]), anchor="rm")
            shown += 1

    def _sparkline(self, big_or_draw, box, series: list[float], color, fixed_max: Optional[float]) -> None:
        img = big_or_draw
        x0, y0, x1, y1 = box
        if len(series) < 2 or x1 - x0 < 8 or y1 - y0 < 8:
            return
        pts_n = min(len(series), 60)
        data = series[-pts_n:]
        top = fixed_max if fixed_max else max(max(data), 1e-9)
        pts = []
        for i, v in enumerate(data):
            px = x0 + (x1 - x0) * i / (pts_n - 1)
            py = y1 - (y1 - y0) * max(0.0, min(1.0, v / top))
            pts.append((px, py))
        layer = Image.new("RGBA", (int(x1 - x0) + 4, int(y1 - y0) + 4), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        shifted = [(px - x0, py - y0) for px, py in pts]
        ld.polygon(shifted + [(shifted[-1][0], layer.height - 4), (shifted[0][0], layer.height - 4)],
                   fill=color[:3] + (55,))
        ld.line(shifted, fill=color, width=max(2, SS), joint="curve")
        region = img.crop((int(x0), int(y0), int(x0) + layer.width, int(y0) + layer.height))
        img.paste(Image.alpha_composite(region, layer), (int(x0), int(y0)))
