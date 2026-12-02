"""TurzxDash entry point.

    TurzxDash.exe / python main.py        open the app (lives in the system tray when you close the window)
    --background                          start hidden in the tray (what "Start with Windows" uses)
    --preview                             never touch the USB screen, just show the preview
    --render out.png                      save one frame as PNG and exit (no window)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dash import APP_NAME, __version__  # noqa: E402
from dash import logs, winutil  # noqa: E402
from dash.config import Config  # noqa: E402
from dash.engine import Engine  # noqa: E402
from dash.sensors import is_admin  # noqa: E402
from dash.single import SingleInstance  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--background", "--minimized", dest="background", action="store_true")
    parser.add_argument("--show", action="store_true", help="open the window even if 'start hidden' is on")
    parser.add_argument("--elevated", action="store_true", help="(internal) restarted with administrator rights")
    parser.add_argument("--preview", action="store_true", help="do not connect to the USB screen")
    parser.add_argument("--render", metavar="PNG", help="render one frame to a PNG file and exit")
    args = parser.parse_args()

    winutil.setup_process()
    logs.setup_logging()
    logs.info(f"{APP_NAME} {__version__} starting (admin={is_admin()}, args={sys.argv[1:]})")
    cfg = Config()

    if args.render:
        import time
        cfg["auto_connect"] = False
        engine = Engine(cfg)
        engine.watcher.start()
        time.sleep(2.5)          # let sensors + wallpaper detection finish a first pass
        engine.rm.refresh(cfg["rainmeter"], engine._screen_size(), force=True)
        engine.compose().save(args.render)
        print(f"saved {args.render}  wallpaper={engine.wallpaper.title!r} via {engine.wallpaper.origin!r}")
        engine.shutdown()
        return

    instance = SingleInstance()
    if not instance.acquire(wait=15.0 if args.elevated else 0.0):
        logs.info("another instance is already running; asked it to show its window")
        return

    if cfg["run_as_admin"] and not is_admin() and not args.elevated and winutil.IS_WINDOWS:
        instance.release()
        flags = ["--elevated"] + (["--background"] if args.background else [])
        if winutil.relaunch_as_admin(flags):
            return
        logs.error("administrator restart was declined; continuing without admin rights")
        if not instance.acquire():
            return

    if args.preview:
        cfg["auto_connect"] = False
    engine = Engine(cfg)

    import tkinter as tk
    from PIL import Image
    from dash.tray import TrayIcon
    from dash.ui import App

    try:
        icon_image = Image.open(winutil.resource_path("assets/icon.png")).convert("RGBA")
    except Exception:
        icon_image = Image.new("RGBA", (64, 64), (0, 200, 230, 255))

    root = tk.Tk()
    engine.start_all()
    hidden = (args.background or bool(cfg["start_minimized"])) and not args.show
    App(root, cfg, engine, start_minimized=hidden, instance=instance, icon_image=icon_image,
        tray_factory=lambda post, state: TrayIcon(icon_image, APP_NAME, post, state))
    root.mainloop()
    logs.info("exited cleanly")


if __name__ == "__main__":
    main()
