# Third-party notices

TurzxDash is released under GPL-3.0 (see `LICENSE`).

* `turzx_protocol.py`, and the tile-diff / "send the last 32 columns first" transport technique in `dash/transport.py`, are the author's own
  earlier TURZX Direct Controller work. That work follows the open-source **turing-smart-screen-python** by Matthieu Houdebine and
  contributors (https://github.com/mathoudebine/turing-smart-screen-python), GPL-3.0 - which is why this project is GPL-3.0 too.
* **LibreHardwareMonitor** (MPL-2.0), shipped through the **HardwareMonitor** Python package by snip3rnick, reads CPU/GPU temperature, fans and
  clocks. Recent versions use the separately installed **PawnIO** driver (https://pawnio.eu); TurzxDash does not bundle it.
* **pythonnet** (MIT), **pystray** (LGPL-3.0), **nvidia-ml-py** (BSD), **psutil** (BSD), **Pillow** (HPND), **NumPy** (BSD),
  **mss** (MIT), **OpenCV** (Apache-2.0), **pyserial** (BSD), **PyInstaller** (GPL-2.0 with bootloader exception).
* Rainmeter is a trademark of its authors; this project only *reads* skin `.ini` files and is not affiliated with it.
  Wallpaper Engine is a product of Wallpaper Engine Team; this project only reads its public config/project files and its documented
  `-control getWallpaper` command.
