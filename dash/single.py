"""One running copy only. A second launch asks the first one to show its window, then exits."""
from __future__ import annotations

import socket
import sys
import threading
import time
from typing import Callable, Optional

PORT = 47653
ADDR = ("127.0.0.1", PORT)


class SingleInstance:
    def __init__(self) -> None:
        self._sock: Optional[socket.socket] = None
        self._on_show: Optional[Callable[[], None]] = None
        self._stop = False

    def acquire(self, wait: float = 0.0) -> bool:
        """True if we are the only instance. With wait>0, keep trying (used when an elevated copy replaces us)."""
        deadline = time.time() + wait
        while True:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                if sys.platform.startswith("win"):
                    # Windows: SO_REUSEADDR would let two copies bind the same port; ask for exclusive ownership instead.
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)  # type: ignore[attr-defined]
                else:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)         # survives TIME_WAIT after a quit
                sock.bind(ADDR)
                sock.listen(4)
                self._sock = sock
                return True
            except OSError:
                sock.close()
                if time.time() >= deadline:
                    self._ping_existing()
                    return False
                time.sleep(0.3)

    @staticmethod
    def _ping_existing() -> None:
        try:
            with socket.create_connection(ADDR, timeout=1.5) as c:
                c.sendall(b"show\n")
        except OSError:
            pass

    def listen(self, on_show: Callable[[], None]) -> None:
        self._on_show = on_show
        threading.Thread(target=self._serve, daemon=True, name="single-instance").start()

    def _serve(self) -> None:
        assert self._sock is not None
        self._sock.settimeout(0.5)
        while not self._stop:
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                data = conn.recv(16)
                if data.startswith(b"show") and self._on_show:
                    self._on_show()
            except OSError:
                pass
            finally:
                conn.close()

    def release(self) -> None:
        self._stop = True
        try:
            if self._sock:
                self._sock.close()
        except OSError:
            pass
        self._sock = None
