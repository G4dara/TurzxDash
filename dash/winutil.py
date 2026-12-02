"""Windows plumbing: admin relaunch, autostart (Run key or elevated scheduled task), DPI, taskbar identity."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

from . import APP_NAME, proc
from .sensors import is_admin

IS_WINDOWS = sys.platform.startswith("win")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
TASK_NAME = APP_NAME


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_command(args: list[str]) -> tuple[str, str]:
    """(executable, parameter string) that starts this app again."""
    quoted = " ".join(f'"{a}"' if " " in a else a for a in args)
    if frozen():
        return sys.executable, quoted
    pyw = Path(sys.executable).with_name("pythonw.exe")
    exe = str(pyw if pyw.exists() else Path(sys.executable))
    main = Path(sys.argv[0]).resolve()
    return exe, f'"{main}" {quoted}'.strip()


def setup_process() -> None:
    """DPI awareness (correct screen size for Rainmeter layouts) + own taskbar identity/icon."""
    if not IS_WINDOWS:
        return
    import ctypes
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)      # per-monitor
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TurzxDash.App")
    except Exception:
        pass


def relaunch_as_admin(args: list[str]) -> bool:
    """Start a new elevated copy (UAC prompt). True if Windows accepted it."""
    if not IS_WINDOWS:
        return False
    import ctypes
    exe, params = app_command(args)
    try:
        return int(ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)) > 32
    except Exception:
        return False


# ---------------------------------------------------------------------------- autostart
def startup_state() -> Optional[str]:
    """'task' (elevated, runs at logon), 'run' (normal), or None."""
    if not IS_WINDOWS:
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, APP_NAME)
            return "run"
    except OSError:
        pass
    out = proc.run(["schtasks", "/Query", "/TN", TASK_NAME], 6.0)
    return "task" if TASK_NAME.lower() in out.lower() else None


def _remove_run_key() -> None:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, APP_NAME)
    except OSError:
        pass


def set_startup(enabled: bool, elevated: bool) -> tuple[bool, str]:
    """Enable/disable starting at logon (hidden in the tray). `elevated` uses a highest-privilege scheduled task,
    which needs this process to be an administrator. Returns (ok, message)."""
    if not IS_WINDOWS:
        return False, "Start with Windows only works on Windows."
    exe, params = app_command(["--background"])
    command = f'"{exe}" {params}'.strip()
    if not enabled:
        _remove_run_key()
        if is_admin():
            proc.run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], 8.0)
        return True, "Start with Windows is off."
    if elevated:
        if not is_admin():
            return False, "Starting with admin rights needs this app to be running as administrator first."
        out = proc.run(["schtasks", "/Create", "/TN", TASK_NAME, "/TR", command, "/SC", "ONLOGON",
                        "/RL", "HIGHEST", "/F"], 10.0)
        if "success" not in out.lower():
            return False, "Could not create the startup task: " + (out.strip() or "no response")
        _remove_run_key()
        return True, "Will start hidden at login with administrator rights."
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, command)
    except OSError as exc:
        return False, f"Could not write the startup entry: {exc}"
    if is_admin():
        proc.run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], 8.0)
    return True, "Will start hidden at login."


def resource_path(relative: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / relative
