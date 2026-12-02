"""Sends frames to the TURZX screen, only re-sending the parts that changed.

The tile-diff and the 'send the last 32 columns first' trick come from the TURZX Direct Controller
(G4dara/Turzx-Direct-Control, GPL-3.0), which found them necessary on real 3.5" panels.
"""
from __future__ import annotations

import time
from typing import Optional

import numpy as np
from PIL import Image

from turzx_protocol import TurzxDisplay, image_to_rgb565_le

SEAM_EDGE = 32


def dirty_tile_rectangles(previous: Image.Image, current: Image.Image, *, tile_width: int = 24,
                          tile_height: int = 16, minimum_changed_fraction: float = 0.01,
                          threshold: int = 10) -> tuple[list[tuple[int, int, int, int]], int]:
    if previous.size != current.size:
        return [(0, 0, current.width, current.height)], current.width * current.height
    old = np.asarray(previous.convert("RGB"), dtype=np.int16)
    new = np.asarray(current.convert("RGB"), dtype=np.int16)
    changed = np.any(np.abs(new - old) >= threshold, axis=2)
    width, height = current.size
    rows: list[list[tuple[int, int]]] = []
    for top in range(0, height, tile_height):
        bottom = min(height, top + tile_height)
        runs: list[tuple[int, int]] = []
        start: Optional[int] = None
        for left in range(0, width, tile_width):
            right = min(width, left + tile_width)
            tile = changed[top:bottom, left:right]
            dirty = bool(tile.size and np.count_nonzero(tile) / tile.size >= minimum_changed_fraction)
            if dirty and start is None:
                start = left
            if not dirty and start is not None:
                runs.append((start, left))
                start = None
        if start is not None:
            runs.append((start, width))
        rows.append(runs)

    rects: list[list[int]] = []
    active: dict[tuple[int, int], list[int]] = {}
    for ri, runs in enumerate(rows):
        top = ri * tile_height
        bottom = min(height, top + tile_height)
        nxt: dict[tuple[int, int], list[int]] = {}
        for run in runs:
            if run in active:
                rect = active[run]
                rect[3] = bottom
            else:
                rect = [run[0], top, run[1], bottom]
                rects.append(rect)
            nxt[run] = rect
        active = nxt
    result = [tuple(r) for r in rects]
    return result, sum((r - l) * (b - t) for l, t, r, b in result)  # type: ignore[misc]


def _columns(raw: bytes, width: int, height: int, left: int, right: int) -> bytes:
    arr = np.frombuffer(raw, dtype=np.uint8).reshape(height, width * 2)
    return arr[:, left * 2:right * 2].tobytes()


class FrameSender:
    FULL_FRACTION = 0.6
    MAX_RECTS = 30

    def __init__(self, display: TurzxDisplay) -> None:
        self.display = display
        self.last: Optional[Image.Image] = None
        self.last_full = 0.0
        self.last_pixels = 0
        self.band_pause = 0.02
        self.last_ms = 0.0

    def reset(self) -> None:
        self.last = None

    def _send_full(self, frame: Image.Image) -> int:
        raw = image_to_rgb565_le(frame)
        w, h = frame.size
        edge = min(SEAM_EDGE, max(0, w // 4))
        band = 64                                      # rows per burst; a short pause between bursts keeps the firmware alive
        def put(data: bytes, bw: int, x: int) -> None:
            row = bw * 2
            for y in range(0, h, band):
                rows = min(band, h - y)
                self.display.display_rgb565(data[y * row:(y + rows) * row], bw, rows, x, y, flush=False)
                time.sleep(self.band_pause)
            self.display.flush()
        if edge < 2:
            put(raw, w, 0)
        else:
            split = w - edge
            put(_columns(raw, w, h, split, w), edge, split)
            put(_columns(raw, w, h, 0, split), split, 0)
        self.last_full = time.time()
        return w * h

    def send(self, frame: Image.Image) -> int:
        started = time.perf_counter()
        frame = frame.convert("RGB")
        stale = time.time() - self.last_full > 3600    # rare full refresh (big bursts are what wedge some screens)
        if self.last is None or self.last.size != frame.size or stale:
            sent = self._send_full(frame)
        else:
            rects, area = dirty_tile_rectangles(self.last, frame)
            total = frame.width * frame.height
            if not rects:
                sent = 0
            elif area > total * self.FULL_FRACTION or len(rects) > self.MAX_RECTS:
                sent = self._send_full(frame)
            else:
                for l, t, r, b in rects:
                    self.display.display_image(frame.crop((l, t, r, b)), l, t, flush=False)
                self.display.flush()
                sent = area
        if sent:
            self.last = frame.copy()
        self.last_pixels = sent
        self.last_ms = (time.perf_counter() - started) * 1000
        return sent
