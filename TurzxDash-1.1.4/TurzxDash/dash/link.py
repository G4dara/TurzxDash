"""The USB link to the screen, isolated in its own thread.

Why a separate thread: a USB write can block for seconds when the device stalls or Windows drops it. That must never freeze
the settings window or the frame renderer. The link owns the serial port exclusively, keeps only the *newest* frame (stale
frames are dropped, never queued), paces its traffic, and recovers by itself:

  * any error  -> close the port cleanly, back off (2, 4, 8 ... 30 s), never hammer a dead device
  * port gone  -> do not even try to open it; wait until Windows lists it again (replug / re-enumeration)
  * port back  -> reconnect, re-send the orientation + brightness, force one full frame
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Callable, Optional

from PIL import Image

BYTE_BUDGET = 110_000          # average bytes/second we allow ourselves to push (a full 480x320 frame is 307 KB)
BACKOFF = (2, 4, 8, 15, 30)
# gentleness levels: (pause after each 4-row write, pause between 64-row bands, average bytes/second)
LEVELS = ((0.003, 0.03, 80_000), (0.008, 0.08, 45_000), (0.015, 0.15, 25_000), (0.030, 0.30, 12_000))


class ScreenLink(threading.Thread):
    def __init__(self, cfg, display=None, log: Optional[Callable[[str], None]] = None,
                 list_ports: Optional[Callable[[], list[str]]] = None) -> None:
        super().__init__(daemon=True, name="turzx-usb")
        self.cfg = cfg
        self._display = display
        self._log = log or (lambda m: None)
        self._list_ports = list_ports
        self.sender = None
        self._wake = threading.Event()
        self._stop_event = threading.Event()
        self._commands: deque[Callable[[], None]] = deque()
        self._frame: Optional[Image.Image] = None
        self._frame_lock = threading.Lock()
        self._want = False
        self._port: Optional[str] = None
        self._paused = False
        self._attempts = 0
        self._next_try = 0.0
        self._not_before = 0.0
        self._last_try = 0.0
        self.level = 0
        self._opens_failed = 0
        self._last_heal = 0.0
        self._last_logged = ""
        self._repeat = 0
        self._stats_lock = threading.Lock()
        self.stats: dict[str, Any] = {"connected": False, "message": "Not connected", "pixels": 0, "kbps": 0.0,
                                      "last_ms": 0.0, "errors": 0, "reconnects": 0, "last_error": "", "stalled": False}
        self._window: deque[tuple[float, int]] = deque()
        self._send_started = 0.0

    # ------------------------------------------------------------------ called from other threads (never block)
    def connect(self, port: Optional[str] = None) -> None:
        self._port = port or None
        self._want = True
        if not self.connected:                          # a manual retry is allowed, but never faster than every 1.5 s
            self._next_try = max(self._last_try + 1.5, 0.0)
        self._wake.set()

    def disconnect(self) -> None:
        self._want = False
        self._commands.append(self._close)
        self._set(message="Disconnected", connected=False)
        self._wake.set()

    def submit(self, frame: Image.Image) -> None:
        with self._frame_lock:
            self._frame = frame

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)

    def apply_settings(self) -> None:
        self._commands.append(self._apply_settings)
        self._wake.set()

    def set_screen(self, on: bool) -> None:
        self._commands.append(lambda: self._screen(on))
        self._wake.set()

    def reset(self) -> None:
        if self.sender is not None:
            self.sender.reset()

    def stop(self) -> None:
        self._stop_event.set()
        self._want = False
        self._wake.set()

    def snapshot(self) -> dict[str, Any]:
        with self._stats_lock:
            snap = dict(self.stats)
        started = self._send_started
        snap["stalled"] = bool(started and time.time() - started > 8.0)   # a write has been stuck for 8 s+
        if snap["stalled"]:
            snap["message"] = "The screen is not accepting data (USB stalled) - waiting..."
        return snap

    def describe(self) -> str:
        s = self.snapshot()
        return (f"Screen link: {'connected' if s['connected'] else 'not connected'} - {s['message']}\n"
                f"  last frame {s['last_ms']:.0f} ms, {s['kbps']:.0f} KB/s, errors {s['errors']}, reconnects {s['reconnects']}"
                + (f"\n  last error: {s['last_error']}" if s["last_error"] else ""))

    # ------------------------------------------------------------------ internals (link thread only)
    def _set(self, **kw: Any) -> None:
        with self._stats_lock:
            self.stats.update(kw)

    @property
    def connected(self) -> bool:
        d = self._display
        return bool(d is not None and d.connected)

    def _ports(self) -> Optional[list[str]]:
        try:
            if self._list_ports is not None:
                return self._list_ports()
            from turzx_protocol import discover_ports
            return [p.device for p in discover_ports()]
        except Exception:
            return None                                # can't tell: just try to open

    def _close(self) -> None:
        try:
            if self._display is not None and self._display.connected:
                self._display.disconnect()
        except Exception:
            pass
        self.sender = None
        self._set(connected=False)

    def _fail(self, exc: BaseException, what: str) -> None:
        lines = [l.strip() for l in f"{type(exc).__name__}: {exc}".splitlines() if l.strip()]
        text = " | ".join(lines[:2])[:200]
        if text == self._last_logged:                   # do not spam the log with the same failure
            self._repeat += 1
            if self._repeat in (10, 100):
                self._log(f"Screen {what} still failing ({self._repeat + 1}x): {text}")
        else:
            self._last_logged, self._repeat = text, 0
            self._log(f"Screen {what} failed: {text}")
        self._close()
        self._send_started = 0.0
        delay = BACKOFF[min(self._attempts, len(BACKOFF) - 1)]
        if what == "send":
            if self.level < len(LEVELS) - 1:
                self.level += 1                         # the device choked: be gentler for the rest of this session
                self._log(f"Slowing USB traffic (level {self.level})")
            delay = max(delay, 5)
        self._opens_failed = self._opens_failed + 1 if what == "connect" else 0
        if self._opens_failed >= 2 and ("not functioning" in text or "Could not open" in text):
            self._heal()                       # a stalled device needs a moment before it is re-opened
        self._attempts += 1
        self._next_try = time.time() + delay
        with self._stats_lock:
            self.stats["errors"] += 1
            self.stats["last_error"] = text
        hint = ""
        if "Could not open" in text:
            hint = " - another program (or a stuck TurzxDash/UsbMonitor process) is holding the port; end it in Task Manager or replug the screen"
        self._set(connected=False, message=f"Screen unavailable ({text.splitlines()[0][:90]}) - retrying in {delay}s{hint}")

    def _connect_once(self) -> None:
        self._last_try = time.time()
        wanted = self._port or (self.cfg["port"] or None)
        ports = self._ports()
        if wanted and ports is not None and wanted not in ports:
            self._set(connected=False, message=f"Waiting for {wanted} - plug the screen in / it is re-starting")
            self._next_try = time.time() + 2.0
            return
        try:
            from turzx_protocol import Orientation, TurzxDisplay
            if self._display is None:
                self._display = TurzxDisplay()
            self._display.orientation = Orientation(int(self.cfg["orientation"]))
            chosen = self._display.connect(wanted)
            self._display.set_brightness(int(self.cfg["brightness"]))
            from .transport import FrameSender
            self.sender = FrameSender(self._display)
            self._apply_level()
        except Exception as exc:
            self._fail(exc, "connect")
            return
        if self._attempts:
            with self._stats_lock:
                self.stats["reconnects"] += 1
            self._log(f"Screen reconnected on {chosen}")
        self._attempts = 0
        self._last_logged = ""
        self.cfg["port"] = chosen
        self.cfg.save()
        self._opens_failed = 0
        self._set(connected=True, message=f"Connected on {chosen}" + (f" (gentle mode {self.level})" if self.level else ""))

    def _apply_level(self) -> None:
        chunk, band, _ = LEVELS[self.level]
        if self._display is not None:
            self._display.chunk_delay = chunk
        if self.sender is not None:
            self.sender.band_pause = band

    def _heal(self) -> None:
        """Windows only, needs admin: restart the USB-serial device (like unplug/replug of the CH340 bridge)."""
        from . import proc
        from .sensors import is_admin
        port = self._port or (self.cfg["port"] or "")
        if not (proc.IS_WINDOWS and port and is_admin()) or time.time() - self._last_heal < 120:
            return
        self._last_heal = time.time()
        self._log(f"Trying to restart the USB device on {port}")
        script = (f"$d = Get-PnpDevice -PresentOnly | Where-Object {{ $_.FriendlyName -match '\\({port}\\)' }};"
                  "foreach ($x in $d) { Disable-PnpDevice -InstanceId $x.InstanceId -Confirm:$false;"
                  " Start-Sleep -Seconds 2; Enable-PnpDevice -InstanceId $x.InstanceId -Confirm:$false }")
        try:
            proc.powershell(script, timeout=25)
        except Exception as exc:
            self._log(f"USB restart failed: {exc}")

    def _apply_settings(self) -> None:
        if not self.connected:
            return
        try:
            from turzx_protocol import Orientation
            self._display.set_orientation(Orientation(int(self.cfg["orientation"])))
            self._display.set_brightness(int(self.cfg["brightness"]))
            if self.sender:
                self.sender.reset()
        except Exception as exc:
            self._fail(exc, "settings")

    def _screen(self, on: bool) -> None:
        if not self.connected:
            return
        try:
            (self._display.screen_on if on else self._display.screen_off)()
            if on and self.sender:
                self.sender.reset()
        except Exception as exc:
            self._fail(exc, "screen on/off")

    def _send(self, frame: Image.Image) -> None:
        self._send_started = time.time()
        try:
            pixels = self.sender.send(frame)
        except Exception as exc:
            self._fail(exc, "send")
            return
        finally:
            took = time.time() - self._send_started
            self._send_started = 0.0
        now = time.time()
        self._window.append((now, pixels * 2))
        while self._window and now - self._window[0][0] > 10:
            self._window.popleft()
        kbps = sum(b for _, b in self._window) / 10.0 / 1024
        self._set(pixels=pixels, last_ms=took * 1000, kbps=kbps)
        if pixels:                                      # pace: spend at most BYTE_BUDGET bytes/s on average
            self._not_before = now + (pixels * 2) / LEVELS[self.level][2]

    def run(self) -> None:
        while not self._stop_event.is_set():
            self._wake.wait(0.2)
            self._wake.clear()
            try:
                while self._commands:
                    self._commands.popleft()()
                now = time.time()
                if self._want and not self.connected and now >= self._next_try:
                    self._connect_once()
                if self.connected and self.sender is not None and not self._paused and time.time() >= self._not_before:
                    with self._frame_lock:
                        frame, self._frame = self._frame, None
                    if frame is not None:
                        self._send(frame)
            except Exception as exc:                    # the link thread must never die
                self._fail(exc, "link loop")
        self._close()
