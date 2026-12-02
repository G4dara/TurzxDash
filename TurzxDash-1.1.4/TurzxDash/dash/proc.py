"""Run helper programs without ever showing a console window (no flashing)."""
from __future__ import annotations

import subprocess
import sys

IS_WINDOWS = sys.platform.startswith("win")
CREATE_NO_WINDOW = 0x08000000


def hidden_kwargs() -> dict:
    if not IS_WINDOWS:
        return {}
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0  # SW_HIDE
    return {"startupinfo": info, "creationflags": CREATE_NO_WINDOW}


def run(cmd: list[str], timeout: float = 4.0) -> str:
    """Run `cmd`, return stdout ('' on any failure). Never opens a window."""
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                             stdin=subprocess.DEVNULL, **hidden_kwargs())
        return out.stdout or ""
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""


def powershell(script: str, timeout: float = 8.0) -> str:
    return run(["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                "-ExecutionPolicy", "Bypass", "-Command", script], timeout)


def popen_hidden(cmd: list[str], **kwargs) -> subprocess.Popen:
    kwargs.update(hidden_kwargs())
    return subprocess.Popen(cmd, **kwargs)
