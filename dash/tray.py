"""System-tray icon (pystray). Every click is turned into a command tuple and handed to the UI thread."""
from __future__ import annotations

from typing import Any, Callable

from PIL import Image


class TrayIcon:
    def __init__(self, image: Image.Image, title: str, post: Callable[[tuple], None],
                 state: Callable[[], dict[str, Any]]) -> None:
        self.image = image
        self.title = title
        self.post = post
        self.state = state
        self.icon = None
        try:
            import pystray  # type: ignore
            self._pystray = pystray
        except Exception:
            self._pystray = None

    @property
    def available(self) -> bool:
        return self._pystray is not None

    def start(self) -> bool:
        if not self._pystray:
            return False
        p = self._pystray
        M, Menu = p.MenuItem, p.Menu

        def cmd(*c):
            return lambda icon, item: self.post(c)

        def show_menu():
            for label, mode in (("Cycle through pages", "cycle"), ("Dashboard", "panels"), ("Rainmeter", "rainmeter"),
                                ("Split: dashboard + Rainmeter", "split"), ("Wallpaper only", "wallpaper")):
                yield M(label, cmd("mode", mode), checked=lambda item, m=mode: self.state().get("mode") == m, radio=True)

        def theme_menu():
            for name in self.state().get("themes", []):
                yield M(name, cmd("theme", name), checked=lambda item, n=name: self.state().get("theme") == n, radio=True)

        menu = Menu(
            M("Open TurzxDash", cmd("open"), default=True),
            Menu.SEPARATOR,
            M("Show", Menu(show_menu)),
            M("Theme", Menu(theme_menu)),
            M("Pause updating", cmd("pause"), checked=lambda item: bool(self.state().get("paused"))),
            M("Screen off", cmd("screen_off"), checked=lambda item: bool(self.state().get("screen_off"))),
            M("Reconnect", cmd("reconnect")),
            Menu.SEPARATOR,
            M("Start with Windows", cmd("startup"), checked=lambda item: bool(self.state().get("startup"))),
            M("Quit", cmd("quit")),
        )
        self.icon = p.Icon("TurzxDash", self.image, self.title, menu)
        try:
            self.icon.run_detached()
        except Exception:
            self.icon = None
            return False
        return True

    def set_title(self, text: str) -> None:
        if self.icon is not None:
            try:
                self.icon.title = text[:120]
            except Exception:
                pass

    def notify(self, message: str, title: str = "TurzxDash") -> None:
        if self.icon is not None:
            try:
                self.icon.notify(message, title)
            except Exception:
                pass

    def stop(self) -> None:
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass
            self.icon = None
