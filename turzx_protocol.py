from __future__ import annotations

import platform
import threading
import time
from dataclasses import dataclass
from enum import IntEnum
from typing import Iterable, Optional

import numpy as np
from PIL import Image
import serial
from serial.tools import list_ports


class Orientation(IntEnum):
    PORTRAIT = 0
    REVERSE_PORTRAIT = 1
    LANDSCAPE = 2
    REVERSE_LANDSCAPE = 3


class Command(IntEnum):
    RESET = 101
    CLEAR = 102
    TO_BLACK = 103
    SCREEN_OFF = 108
    SCREEN_ON = 109
    SET_BRIGHTNESS = 110
    SET_ORIENTATION = 121
    DISPLAY_BITMAP = 197
    HELLO = 69


@dataclass(frozen=True)
class PortInfo:
    device: str
    description: str
    hwid: str
    vid: Optional[int]
    pid: Optional[int]
    serial_number: Optional[str]

    @property
    def label(self) -> str:
        details = self.description or "Serial device"
        return f"{self.device} — {details}"

    @property
    def looks_like_turzx(self) -> bool:
        serial_id = (self.serial_number or "").upper()
        desc = (self.description or "").upper()
        if serial_id in {"USB35INCHIPS", "USB35INCHIPSV2"}:
            return True
        if self.vid == 0x1A86 and self.pid == 0x5722:
            return True
        return "USB SERIAL" in desc and "BLUETOOTH" not in desc


def discover_ports() -> list[PortInfo]:
    ports: list[PortInfo] = []
    for port in list_ports.comports():
        ports.append(
            PortInfo(
                device=port.device,
                description=port.description or "",
                hwid=port.hwid or "",
                vid=port.vid,
                pid=port.pid,
                serial_number=port.serial_number,
            )
        )
    return ports


def auto_detect_port() -> Optional[str]:
    ports = discover_ports()
    for port in ports:
        serial_id = (port.serial_number or "").upper()
        if serial_id in {"USB35INCHIPS", "USB35INCHIPSV2"}:
            return port.device
    for port in ports:
        if port.vid == 0x1A86 and port.pid == 0x5722:
            return port.device
    for port in ports:
        if port.looks_like_turzx:
            return port.device
    return None


def image_to_rgb565_le(image: Image.Image) -> bytes:
    """Convert a PIL image to little-endian RGB565 bytes."""
    rgb = np.asarray(image.convert("RGB"), dtype=np.uint16)
    packed = ((rgb[..., 0] >> 3) << 11) | ((rgb[..., 1] >> 2) << 5) | (rgb[..., 2] >> 3)
    return packed.astype("<u2", copy=False).tobytes()


def _chunks(data: bytes, size: int) -> Iterable[memoryview]:
    view = memoryview(data)
    for offset in range(0, len(view), size):
        yield view[offset : offset + size]


class TurzxDisplay:
    """Direct controller for the original 3.5-inch TURZX/Turing UART display."""

    NATIVE_WIDTH = 320
    NATIVE_HEIGHT = 480

    def __init__(self) -> None:
        self.serial: Optional[serial.Serial] = None
        self.port: Optional[str] = None
        self.orientation = Orientation.LANDSCAPE
        self._lock = threading.RLock()
        self.model_response: bytes = b""
        self.chunk_delay = 0.0          # seconds to pause after each 4-row write (gentler on the device)

    @property
    def connected(self) -> bool:
        return bool(self.serial and self.serial.is_open)

    @property
    def size(self) -> tuple[int, int]:
        if self.orientation in (Orientation.PORTRAIT, Orientation.REVERSE_PORTRAIT):
            return self.NATIVE_WIDTH, self.NATIVE_HEIGHT
        return self.NATIVE_HEIGHT, self.NATIVE_WIDTH

    def connect(self, port: str | None = None) -> str:
        with self._lock:
            if self.connected:
                self.disconnect()
            chosen = port or auto_detect_port()
            if not chosen:
                raise RuntimeError("No likely TURZX serial device was found. Select a COM port manually.")
            try:
                self.serial = serial.Serial(
                    chosen,
                    baudrate=115200,
                    timeout=0.25,
                    write_timeout=6,
                    rtscts=True,
                )
            except Exception as exc:
                raise RuntimeError(
                    f"Could not open {chosen}. Close UsbMonitor.exe or any other app using the display, then retry.\n\n{exc}"
                ) from exc
            try:
                # Keep a moderate queue. Very large queued writes can overrun some
                # CH340/TURZX firmware combinations and show up as a repeated strip
                # at the right edge of a bitmap.
                self.serial.set_buffer_size(rx_size=16 * 1024, tx_size=64 * 1024)
            except (AttributeError, OSError, serial.SerialException):
                pass
            self.port = chosen
            self.model_response = self._hello()
            self.set_orientation(self.orientation)
            return chosen

    def disconnect(self) -> None:
        with self._lock:
            if self.serial is not None:
                try:
                    self.serial.close()
                finally:
                    self.serial = None
                    self.port = None

    def _require_connection(self) -> serial.Serial:
        if not self.serial or not self.serial.is_open:
            raise RuntimeError("The TURZX display is not connected.")
        return self.serial

    def _write(self, data: bytes | bytearray | memoryview) -> None:
        """Write the whole buffer, handling rare partial writes explicitly."""
        port = self._require_connection()
        view = memoryview(data)
        total = 0
        while total < len(view):
            written = port.write(view[total:])
            if not written:
                raise serial.SerialTimeoutException("The display stopped accepting USB data.")
            total += written

    def flush(self) -> None:
        """Wait until queued USB data has reached the device."""
        self._require_connection().flush()

    def _hello(self) -> bytes:
        port = self._require_connection()
        try:
            port.reset_input_buffer()
            port.write(bytes([Command.HELLO]) * 6)
            time.sleep(0.08)
            response = port.read(6)
            port.reset_input_buffer()
            return response
        except serial.SerialException:
            return b""

    @staticmethod
    def _encode_command(command: Command, x: int = 0, y: int = 0, ex: int = 0, ey: int = 0) -> bytes:
        if min(x, y, ex, ey) < 0:
            raise ValueError("Coordinates cannot be negative")
        return bytes(
            [
                x >> 2,
                ((x & 0x03) << 6) + (y >> 4),
                ((y & 0x0F) << 4) + (ex >> 6),
                ((ex & 0x3F) << 2) + (ey >> 8),
                ey & 0xFF,
                int(command),
            ]
        )

    def send_command(self, command: Command, x: int = 0, y: int = 0, ex: int = 0, ey: int = 0) -> None:
        with self._lock:
            self._write(self._encode_command(command, x, y, ex, ey))

    def set_orientation(self, orientation: Orientation) -> None:
        with self._lock:
            orientation = Orientation(int(orientation))
            self.orientation = orientation
            width, height = self.size
            payload = bytearray(16)
            payload[5] = int(Command.SET_ORIENTATION)
            payload[6] = int(orientation) + 100
            payload[7] = (width >> 8) & 0xFF
            payload[8] = width & 0xFF
            payload[9] = (height >> 8) & 0xFF
            payload[10] = height & 0xFF
            self._write(payload)

    def set_brightness(self, percent: int) -> None:
        percent = max(0, min(100, int(percent)))
        absolute = int(255 - (percent / 100.0) * 255)
        self.send_command(Command.SET_BRIGHTNESS, absolute, 0, 0, 0)

    def screen_on(self) -> None:
        self.send_command(Command.SCREEN_ON)

    def screen_off(self) -> None:
        self.send_command(Command.SCREEN_OFF)

    def clear(self) -> None:
        with self._lock:
            current = self.orientation
            self.set_orientation(Orientation.PORTRAIT)
            self.send_command(Command.CLEAR)
            self.set_orientation(current)

    def black(self) -> None:
        # The firmware has a dedicated instant black-screen command. Sending a
        # complete black bitmap would waste the same bandwidth as a full frame.
        self.send_command(Command.TO_BLACK)

    def reset(self) -> None:
        self.send_command(Command.RESET)

    def display_rgb565(
        self,
        raw: bytes | bytearray | memoryview,
        width: int,
        height: int,
        x: int = 0,
        y: int = 0,
        *,
        flush: bool = True,
    ) -> None:
        """Display already-converted RGB565 pixels without re-encoding the image.

        Animated-image playback can prepare every GIF frame once, then send the
        exact USB payload repeatedly. This removes Pillow/NumPy conversion work
        from the time-critical playback loop.
        """
        with self._lock:
            width = int(width)
            height = int(height)
            screen_width, screen_height = self.size
            if width <= 0 or height <= 0:
                return
            if x < 0 or y < 0 or x + width > screen_width or y + height > screen_height:
                raise ValueError("Prepared bitmap is outside the display")
            view = memoryview(raw)
            expected = width * height * 2
            if len(view) != expected:
                raise ValueError(f"RGB565 payload has {len(view)} bytes; expected {expected}")

            command = self._encode_command(Command.DISPLAY_BITMAP, x, y, x + width - 1, y + height - 1)

            # Match the proven reference implementation: send the command first,
            # then row-aligned chunks instead of one enormous command+bitmap write.
            # Some Windows USB-serial drivers accept the giant write but the panel
            # drops/reuses its tail, producing a repeated vertical strip. Four rows
            # per write is fast while keeping every transfer boundary pixel-aligned.
            self._write(command)
            row_bytes = width * 2
            chunk_size = max(row_bytes, row_bytes * 4)
            delay = self.chunk_delay
            for chunk in _chunks(view, chunk_size):
                self._write(chunk)
                if delay:
                    time.sleep(delay)
            if flush or platform.system() == "Darwin":
                self.flush()

    def display_image(self, image: Image.Image, x: int = 0, y: int = 0, *, flush: bool = True) -> None:
        """Display a rectangle using the safe row-aligned bitmap transport."""
        with self._lock:
            screen_width, screen_height = self.size
            image = image.convert("RGB")
            if x < 0 or y < 0 or x >= screen_width or y >= screen_height:
                raise ValueError("Image position is outside the display")
            max_width = screen_width - x
            max_height = screen_height - y
            if image.width > max_width or image.height > max_height:
                image = image.crop((0, 0, min(image.width, max_width), min(image.height, max_height)))
            if image.width <= 0 or image.height <= 0:
                return
            raw = image_to_rgb565_le(image)
            self.display_rgb565(raw, image.width, image.height, x, y, flush=flush)

    def __enter__(self) -> "TurzxDisplay":
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.disconnect()
