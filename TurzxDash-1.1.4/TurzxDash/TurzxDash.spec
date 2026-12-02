# -*- mode: python ; coding: utf-8 -*-
# Build:  pyinstaller TurzxDash.spec --noconfirm      (build_exe.bat does this for you)
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH)

datas = [(str(ROOT / "assets"), "assets"), (str(ROOT / "themes"), "themes")]
binaries = []
hiddenimports = ["pystray._win32", "serial.tools.list_ports_windows", "PIL._tkinter_finder"]

# packages that carry DLLs / data files PyInstaller cannot discover by itself
for package in ("HardwareMonitor", "pythonnet", "clr_loader", "pynvml"):
    try:
        d, b, h = collect_all(package)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception as exc:                      # optional: the app runs without them
        print(f"[spec] skipping {package}: {exc}")

a = Analysis(
    ["main.py"],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["matplotlib", "scipy", "pandas", "IPython", "pytest", "notebook"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TurzxDash",
    console=False,                                # no console window, ever
    icon=str(ROOT / "assets" / "icon.ico"),
    version=str(ROOT / "version_info.txt"),
    uac_admin=False,                              # the app elevates itself only if you turn on "Run as administrator"
    disable_windowed_traceback=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="TurzxDash")
