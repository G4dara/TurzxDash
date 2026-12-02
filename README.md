# TurzxDash

A live dashboard for the **3.5" TURZX / Turing USB screen** that copies *whatever you are using right now*:

* **Your wallpaper** - follows Wallpaper Engine (including playlists) and falls back to the Windows wallpaper. Video wallpapers become a still frame.
* **Your Rainmeter skins** - reads the skins you have loaded and redraws them on the small screen (fonts, colours, bars, rings, graphs, images, variables, `@Include`).
* **Hardware panels with toggles** - clock, date, CPU, GPU, RAM, disk, network, temperatures + fan, uptime, battery.
* **Split mode** - half dashboard, half Rainmeter (side by side in landscape, stacked in portrait).
* **Lives in the system tray** - close the window and it keeps running; start with Windows, hidden.

## Status: alpha

Designed, directed and tested by me (G4dara) on my own PC and screen; the code was written together with Claude (Anthropic's AI assistant). The core logic is covered by automated tests that run without hardware
(`tests/`), but the Windows-specific parts have **not** been verified on every setup. Tick these off as you confirm them on your own PC:

- [ ] Frames reach the 3.5" screen (landscape + portrait) and the seam / repeated-strip fix holds
- [ ] Follows the current Wallpaper Engine wallpaper, including a playlist change
- [ ] Rainmeter skins render acceptably (fixed test skin only so far - real skins vary, see *Not supported*)
- [ ] GPU %, CPU/GPU temperature and fan show real values (admin + PawnIO for CPU temp / fans)
- [ ] Tray menu, close-to-tray, single instance, *Run as administrator*, *Start with Windows*
- [ ] `build_exe.bat` produces a working `TurzxDash.exe` and installer

**Known issue:** on my screen the USB link can lock up after a few minutes and needs a replug. Version 1.1.4 sends data more gently and
recovers on its own where it can, but it is not confirmed fixed (it may be the screen, cable or USB power). Reports from other setups are welcome.

Found something broken? Open an issue and paste the **Sensors** box (System tab) and the last lines of `%APPDATA%\TurzxDash\logs\turzxdash.log`.
Not affiliated with TURZX, Turing, Rainmeter or Wallpaper Engine.

## Get it running

### A) The app (recommended): build `TurzxDash.exe` once

1. Install Python 3.12 from python.org (tick **Add python.exe to PATH**, keep the default tcl/tk option).
2. Double-click **`build_exe.bat`** (3-6 min the first time). It produces
   * `dist\TurzxDash\TurzxDash.exe` - the app (keep the whole folder together),
   * `dist\TurzxDash-<version>-portable.zip` - the same, zipped,
   * `installer_out\TurzxDash-Setup-<version>.exe` - a proper installer, **if** [Inno Setup 6](https://jrsoftware.org/isinfo.php) is installed.
3. Close the official **`UsbMonitor.exe`** (also in the tray) - only one program can own the screen.
4. Run `TurzxDash.exe`. It connects automatically.

No PC to build on? Push this folder to a GitHub repo and run the **Build Windows app** workflow (`.github/workflows/build-windows.yml`) - it builds the installer and zip in the cloud.

### B) Run from source
Double-click `install_and_run.bat` (next time `run.bat`). `run_debug.bat` shows a console for troubleshooting.

## Tray & background

Closing the window hides it to the tray (right-click the icon): **Open**, **Show** (cycle / dashboard / split / Rainmeter / wallpaper), **Theme**, **Pause updating**, **Screen off**, **Reconnect**, **Start with Windows**, **Quit**. Starting a second copy just opens the first one's window. Logs: `%APPDATA%\TurzxDash\logs\turzxdash.log` (System tab -> *Open log folder*).

No console windows appear: every helper program runs hidden, and most readings are done inside the app, not by launching programs.

## Temperatures, fans and GPU

The System tab has a **Sensors** box that says exactly why a value shows `--`.

| Reading | Needs |
|---|---|
| CPU / RAM / disk / network / battery | nothing |
| GPU load, temp, VRAM (NVIDIA) | nothing - read via NVML |
| GPU load, temp (AMD / Intel) | the `HardwareMonitor` package (included in the exe) |
| **CPU temperature and fan speed** | **run as administrator** + the free **PawnIO** driver (`winget install PawnIO`, or tick it in the installer) |

Windows hides CPU temperature and fans from normal programs, so this is unavoidable. Tick **System -> Run as administrator**: the app restarts once with a UAC prompt and remembers. *Start with Windows* then uses an elevated scheduled task so there is no prompt at every login.

## Split mode

Screen tab -> *Show* -> **Split**, or tray -> Show -> Split. Panels tab -> *Split mode* lets you choose what the dashboard half shows, how wide it is, and which side it sits on. If you have several Rainmeter skins loaded, the other half rotates through them (*Seconds per page*). Split can also be one of the pages in the normal cycle.

## How it follows your stuff

| What | How |
|---|---|
| Wallpaper Engine | `wallpaper64.exe -control getWallpaper` (hidden, every 15 s or when its `config.json` changes), else `config.json`; then the wallpaper's `project.json` |
| Video wallpaper | a frame from the video (Wallpaper tab -> *Video still at*) |
| Scene / web wallpaper | cannot be rendered outside Wallpaper Engine, so its preview image is used. For an **exact** copy choose *Screen capture* as the source |
| Windows wallpaper | `SystemParametersInfo` / `TranscodedWallpaper` |
| Rainmeter | `%APPDATA%\Rainmeter\Rainmeter.ini` (loaded skins) + `Documents\Rainmeter\Skins` |

**Rainmeter support** - measures: Calc (full formulas), CPU, PhysicalMemory, SwapMemory, FreeDiskSpace, NetIn/Out/Total, Time, Uptime, String, Loop, Substitute, and plugin measures that look like CPU/GPU/RAM/disk/network/temperature/fan counters (matched by name; correct a wrong guess on the Rainmeter tab with `MeasureName=gpu_temp`). Meters: String, Image, Bar, Roundline, Line, Histogram, Rotator, Shape (rectangle/ellipse/line), Button (as image). **Not supported** (listed on the Rainmeter tab): Lua scripts, WebParser/weather/RSS, Bitmap meters, SVG images, mouse actions.

## Themes

Themes tab: pick one of 8, tweak colours / gauge style / font / blur / opacity, *Save as new theme*. They are JSON files in `%APPDATA%\TurzxDash\themes` (see `themes/Aurora.json`). Gauge styles: `ring`, `bar`, `spark`, `text`.

## Troubleshooting

* **Could not open COMx** - close UsbMonitor.exe / any serial tool, replug the screen.
* **A value shows `--`** - read the *Sensors* box (System tab); it names the missing piece.
* **Wallpaper not detected** - the Wallpaper tab shows what was found and how; *A file I choose* is the workaround.
* **Window disappeared** - it is in the tray (bottom-right, maybe under the `^`). Launch the exe again to bring it back.
* Config: `%APPDATA%\TurzxDash\config.json`.

## Tests

`python tests/test_core.py`, `python tests/test_background.py`, `python tests/test_wire_and_ui.py` (no hardware needed). `python tests/render_demo.py` renders sample pages with fake data into `tests/out`.

License: GPL-3.0 (`LICENSE`, `THIRD_PARTY_NOTICES.md`).

## Credits

* Created by [G4dara](https://github.com/G4dara). Built with the help of Claude (Anthropic) - I set the goals, tested on real hardware and
  fixed what broke; Claude wrote much of the code.
* The screen protocol approach derives from [turing-smart-screen-python](https://github.com/mathoudebine/turing-smart-screen-python) (GPL-3.0),
  which is why this project is GPL-3.0 too. See `THIRD_PARTY_NOTICES.md`.
