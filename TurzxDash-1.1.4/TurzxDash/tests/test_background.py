"""Tests for sensors (fake HardwareMonitor), hidden processes, single instance, tray, split mode and tray->UI commands."""
import sys, types, tempfile, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import test_core  # noqa: F401  (pyserial stub)
from PIL import Image


# ----------------------------------------------------------------------------- fake HardwareMonitor library
class FakeSensor:
    def __init__(self, kind, name, value):
        self.SensorType, self.Name, self.Value = kind, name, value


class FakeHW:
    def __init__(self, htype, name, sensors, subs=(), ident=None):
        self.HardwareType, self.Name, self.Sensors, self.SubHardware = htype, name, list(sensors), list(subs)
        self.Identifier = ident or f"/{htype}/{name}"
        self.updated = 0

    def Update(self):
        self.updated += 1


def install_fake_hardwaremonitor(hardware, closed=None):
    class Computer:
        def __init__(self):
            self.Hardware = hardware

        def Open(self):
            pass

        def Close(self):
            if closed is not None:
                closed.append(1)

    pkg = types.ModuleType("HardwareMonitor")
    hw_mod = types.ModuleType("HardwareMonitor.Hardware")
    hw_mod.Computer = Computer
    util = types.ModuleType("HardwareMonitor.Util")
    util.SensorTypeString = {}
    util.HardwareTypeString = {}
    pkg.Hardware, pkg.Util = hw_mod, util
    return {"HardwareMonitor": pkg, "HardwareMonitor.Hardware": hw_mod, "HardwareMonitor.Util": util}


class LhmTests(unittest.TestCase):
    def make_machine(self):
        cpu = FakeHW("Cpu", "Ryzen", [
            FakeSensor("Temperature", "Core (Tctl/Tdie)", 61.0),
            FakeSensor("Temperature", "CPU Core #1", 55.0),
            FakeSensor("Clock", "Core #1", 4200.0), FakeSensor("Clock", "Core #2", 4000.0),
        ])
        igpu = FakeHW("GpuIntel", "UHD", [FakeSensor("Load", "GPU Core", 3.0), FakeSensor("Temperature", "GPU Core", 40.0)])
        dgpu = FakeHW("GpuNvidia", "RTX", [
            FakeSensor("Load", "GPU Core", 77.0), FakeSensor("Temperature", "GPU Core", 68.0),
            FakeSensor("Temperature", "GPU Hot Spot", 80.0),
            FakeSensor("Clock", "GPU Core", 1900.0), FakeSensor("Power", "GPU Package", 180.0),
            FakeSensor("SmallData", "GPU Memory Used", 4096.0), FakeSensor("SmallData", "GPU Memory Total", 8192.0),
            FakeSensor("Fan", "GPU Fan", 1200.0),
        ])
        superio = FakeHW("SuperIO", "Nuvoton", [FakeSensor("Fan", "Fan #1", 900.0), FakeSensor("Fan", "CPU Fan", 1450.0),
                                               FakeSensor("Fan", "Fan #3", 0.0)])
        board = FakeHW("Motherboard", "MSI", [], subs=[superio])
        return [cpu, igpu, dgpu, board]

    def test_parses_everything(self):
        from dash.lhm import LHMReader
        machine = self.make_machine()
        with mock.patch.dict(sys.modules, install_fake_hardwaremonitor(machine)):
            reader = LHMReader()
            out, status = reader.read(is_admin=True)
        self.assertEqual(out["cpu_temp"], 61.0)                       # Tctl, not the single core
        self.assertAlmostEqual(out["cpu_clock"], 4100.0)
        self.assertEqual(out["gpu"], 77.0)                            # discrete card beats the Intel iGPU
        self.assertEqual(out["gpu_temp"], 68.0)                       # GPU Core, not Hot Spot
        self.assertEqual(out["gpu_clock"], 1900.0)
        self.assertEqual(out["gpu_mem_total"], 8192 * 1024 * 1024)
        self.assertEqual(out["fan"], 1450.0)                          # CPU fan preferred; 0 rpm ignored
        self.assertTrue(status.startswith("OK"))
        self.assertTrue(all(h.updated >= 1 for h in machine))         # sub-hardware also updated
        self.assertEqual(machine[3].SubHardware[0].updated, 1)

    def test_no_admin_hint_when_cpu_temp_missing(self):
        from dash.lhm import LHMReader
        cpu = FakeHW("Cpu", "Intel", [FakeSensor("Load", "CPU Total", 10.0)])
        with mock.patch.dict(sys.modules, install_fake_hardwaremonitor([cpu])):
            out, status = LHMReader().read(is_admin=False)
        self.assertNotIn("cpu_temp", out)
        self.assertIn("administrator", status)
        self.assertIn("PawnIO", status)

    def test_missing_package_is_reported_not_raised(self):
        from dash.lhm import LHMReader
        with mock.patch.dict(sys.modules, {"HardwareMonitor": None, "HardwareMonitor.Hardware": None}):
            out, status = LHMReader().read(is_admin=True)
        self.assertEqual(out, {})
        self.assertIn("not installed", status)

    def test_close_called(self):
        from dash.lhm import LHMReader
        closed = []
        with mock.patch.dict(sys.modules, install_fake_hardwaremonitor([], closed)):
            r = LHMReader()
            r.read(True)
            r.close()
        self.assertEqual(closed, [1])


class ProcTests(unittest.TestCase):
    def test_run_returns_output_or_empty(self):
        from dash import proc
        self.assertEqual(proc.run([sys.executable, "-c", "print('hi')"]).strip(), "hi")
        self.assertEqual(proc.run(["definitely-not-a-real-program"]), "")
        if not sys.platform.startswith("win"):
            self.assertEqual(proc.hidden_kwargs(), {})   # only populated on Windows

    def test_hidden_flags_on_windows(self):
        from dash import proc
        fake_si = mock.MagicMock()
        with mock.patch.object(proc, "IS_WINDOWS", True), \
                mock.patch.object(proc.subprocess, "STARTUPINFO", return_value=fake_si, create=True), \
                mock.patch.object(proc.subprocess, "STARTF_USESHOWWINDOW", 1, create=True):
            kw = proc.hidden_kwargs()
        self.assertEqual(kw["creationflags"], 0x08000000)       # CREATE_NO_WINDOW
        self.assertEqual(kw["startupinfo"].wShowWindow, 0)      # SW_HIDE


class SingleInstanceTests(unittest.TestCase):
    def test_second_instance_asks_first_to_show(self):
        from dash import single
        import random
        port = random.randint(48000, 60000)          # fresh port per run: leftovers from earlier runs can't interfere
        single.PORT = port
        single.ADDR = ("127.0.0.1", port)
        a, b = single.SingleInstance(), single.SingleInstance()
        shown = []
        try:
            self.assertTrue(a.acquire())
            a.listen(lambda: shown.append(1))
            self.assertFalse(b.acquire())
            import time
            for _ in range(20):
                if shown:
                    break
                time.sleep(0.1)
            self.assertEqual(shown, [1])
        finally:
            a.release()
        c = single.SingleInstance()
        self.assertTrue(c.acquire(wait=2.0))                     # free again after the first quits (elevated restart)
        c.release()


class TrayTests(unittest.TestCase):
    def test_menu_builds_and_posts_commands(self):
        posted, created = [], {}

        class Item:
            def __init__(self, text, action=None, checked=None, radio=False, default=False):
                self.text, self.action, self.checked = text, action, checked

        class Menu:
            SEPARATOR = object()
            def __init__(self, *items):
                self.items = items

        class Icon:
            def __init__(self, name, image, title, menu):
                self.title, self.menu = title, menu
                created["icon"] = self
            def run_detached(self): created["running"] = True
            def stop(self): created["running"] = False
            def notify(self, m, t): created["note"] = m

        fake = types.ModuleType("pystray")
        fake.Menu, fake.MenuItem, fake.Icon = Menu, Item, Icon
        with mock.patch.dict(sys.modules, {"pystray": fake}):
            from dash.tray import TrayIcon
            state = {"mode": "split", "theme": "Midnight", "themes": ["Midnight", "Glass"], "paused": True}
            tray = TrayIcon(Image.new("RGBA", (16, 16)), "x", posted.append, lambda: state)
            self.assertTrue(tray.available)
            self.assertTrue(tray.start())
            self.assertTrue(created["running"])
            menu = created["icon"].menu
            labels = [i.text for i in menu.items if hasattr(i, "text")]
            self.assertIn("Quit", labels)
            self.assertIn("Pause updating", labels)
            quit_item = next(i for i in menu.items if getattr(i, "text", "") == "Quit")
            quit_item.action(None, quit_item)
            self.assertEqual(posted[-1], ("quit",))
            pause = next(i for i in menu.items if getattr(i, "text", "") == "Pause updating")
            self.assertTrue(pause.checked(pause))
            show = next(i for i in menu.items if getattr(i, "text", "") == "Show")
            modes = list(show.action.items[0]())          # pystray calls the generator each time the menu opens
            sel = next(m for m in modes if m.text.startswith("Split"))
            self.assertTrue(sel.checked(sel))
            sel.action(None, sel)
            self.assertEqual(posted[-1], ("mode", "split"))
            tray.set_title("hello"); self.assertEqual(created["icon"].title, "hello")
            tray.notify("hey"); self.assertEqual(created["note"], "hey")
            tray.stop(); self.assertFalse(created["running"])

    def test_missing_pystray_is_not_fatal(self):
        with mock.patch.dict(sys.modules, {"pystray": None}):
            from dash.tray import TrayIcon
            tray = TrayIcon(Image.new("RGBA", (16, 16)), "x", lambda c: None, lambda: {})
            self.assertFalse(tray.available)
            self.assertFalse(tray.start())


class SplitTests(unittest.TestCase):
    def setUp(self):
        from dash.config import Config
        from dash.engine import Engine
        from dash.sensors import FakeSensors
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(Path(self.tmp.name) / "c.json")
        self.cfg.data["auto_connect"] = False
        fx = ROOT / "tests" / "fixtures"
        self.cfg.data["rainmeter"]["settings_path"] = str(fx / "Rainmeter.ini")
        self.cfg.data["rainmeter"]["skins_path"] = str(fx / "Skins")
        self.eng = Engine(self.cfg, sensors=FakeSensors())
        self.eng.rm.refresh(self.cfg["rainmeter"], (1920, 1080), force=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_rects_landscape_and_portrait(self):
        d, r = self.eng._split_rects((480, 320))
        self.assertEqual((d, r), ((0, 0, 240, 320), (240, 0, 480, 320)))
        self.cfg.data["split"]["dashboard_first"] = False
        d, r = self.eng._split_rects((480, 320))
        self.assertEqual((d, r), ((240, 0, 480, 320), (0, 0, 240, 320)))
        self.cfg.data["split"]["ratio"] = 0.4
        d, r = self.eng._split_rects((320, 480))
        self.assertEqual(d[3] - d[1], 192)                          # portrait: stacked, dashboard share 40%
        self.assertEqual(r[1] if r[1] else r[3], r[1] or r[3])

    def test_split_page_renders_both_halves(self):
        self.cfg.data["mode"] = "split"
        self.assertEqual(self.eng._pages(), [("split", None)])
        img = self.eng.compose()
        self.assertEqual(img.size, (480, 320))
        self.assertIn("Split", self.eng.page_name)
        self.assertIn("System.ini", self.eng.page_name)
        left = img.crop((0, 0, 240, 320)); right = img.crop((240, 0, 480, 320))
        self.assertNotEqual(left.tobytes(), right.tobytes())
        self.assertEqual(self.eng.errors, [])

    def test_split_without_rainmeter_still_works(self):
        self.cfg.data["rainmeter"]["skins_path"] = str(Path(self.tmp.name) / "nope")
        self.cfg.data["rainmeter"]["settings_path"] = str(Path(self.tmp.name) / "nope.ini")
        self.eng.rm.refresh(self.cfg["rainmeter"], (1920, 1080), force=True)
        img = self.eng.compose(page=("split", None))
        self.assertEqual(img.size, (480, 320))

    def test_split_in_cycle_pages(self):
        self.cfg.data["mode"] = "cycle"
        self.cfg.data["cycle_pages"] = ["split", "wallpaper"]
        kinds = [p[0] for p in self.eng._pages()]
        self.assertEqual(kinds, ["split", "wallpaper"])

    def test_pause_and_screen_flags(self):
        self.eng.set_paused(True)
        self.assertTrue(self.eng.paused)
        self.eng.set_screen(False)                                  # no display attached: must not raise
        self.assertFalse(self.eng.screen_on)


class UiCommandTests(unittest.TestCase):
    def build(self, tray=None):
        tk = mock.MagicMock(name="tkinter"); ttk = mock.MagicMock(name="ttk")
        tk.ttk = ttk; tk.TclError = Exception
        imagetk = types.ModuleType("PIL.ImageTk"); imagetk.PhotoImage = lambda im: object()
        patcher = mock.patch.dict(sys.modules, {"tkinter": tk, "tkinter.ttk": ttk, "tkinter.colorchooser": mock.MagicMock(),
                                                "tkinter.filedialog": mock.MagicMock(), "tkinter.messagebox": mock.MagicMock(),
                                                "PIL.ImageTk": imagetk})
        patcher.start(); self.addCleanup(patcher.stop)
        import importlib
        sys.modules.pop("dash.ui", None)
        ui = importlib.import_module("dash.ui")
        from dash.config import Config
        from dash.engine import Engine
        from dash.sensors import FakeSensors
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        cfg = Config(Path(tmp.name) / "c.json"); cfg.data["auto_connect"] = False
        eng = Engine(cfg, sensors=FakeSensors())
        eng.last_frame = Image.new("RGB", (480, 320))
        root = mock.MagicMock(); root.state.return_value = "normal"
        factory = (lambda post, state: tray) if tray else None
        with mock.patch.object(ui.winutil, "startup_state", return_value=None):
            app = ui.App(root, cfg, eng, tray_factory=factory, icon_image=Image.new("RGBA", (64, 64)))
        return ui, app, root, cfg, eng

    def test_tray_commands_reach_the_app(self):
        tray = mock.MagicMock(); tray.start.return_value = True
        ui, app, root, cfg, eng = self.build(tray)
        app.post_command(("mode", "split")); app.post_command(("pause",)); app.post_command(("open",))
        app.post_command(("theme", "Glass")); app.post_command(("screen_off",))
        app._poll_commands()
        self.assertEqual(cfg["mode"], "split")
        self.assertTrue(eng.paused)
        self.assertFalse(eng.screen_on)
        self.assertEqual(cfg["theme"], "Glass")
        root.deiconify.assert_called()
        state = app.tray_state()
        self.assertEqual((state["mode"], state["paused"], state["screen_off"]), ("split", True, True))
        self.assertIn("Glass", state["themes"])

    def test_close_button_hides_to_tray_then_quit_exits(self):
        tray = mock.MagicMock(); tray.start.return_value = True
        ui, app, root, cfg, eng = self.build(tray)
        app.on_close_button()
        root.withdraw.assert_called_once()
        tray.notify.assert_called_once()
        root.destroy.assert_not_called()
        app.post_command(("quit",)); app._poll_commands()
        root.destroy.assert_called_once()
        tray.stop.assert_called_once()

    def test_without_tray_close_quits(self):
        ui, app, root, cfg, eng = self.build(None)
        app.on_close_button()
        root.destroy.assert_called_once()

    def test_hidden_window_skips_refresh(self):
        tray = mock.MagicMock(); tray.start.return_value = True
        ui, app, root, cfg, eng = self.build(tray)
        root.state.return_value = "withdrawn"
        before = app.preview.configure.call_count
        app._tick()
        self.assertEqual(app.preview.configure.call_count, before)   # nothing redrawn while hidden
        tray.set_title.assert_called()


class WinUtilTests(unittest.TestCase):
    def test_app_command_source_and_frozen(self):
        from dash import winutil
        exe, params = winutil.app_command(["--background"])
        self.assertIn("--background", params)
        with mock.patch.object(winutil.sys, "frozen", True, create=True), \
                mock.patch.object(winutil.sys, "executable", r"C:\Apps\TurzxDash\TurzxDash.exe"):
            exe, params = winutil.app_command(["--elevated", "--show"])
        self.assertEqual(exe, r"C:\Apps\TurzxDash\TurzxDash.exe")
        self.assertEqual(params, "--elevated --show")

    @unittest.skipIf(sys.platform.startswith("win"), "checks the non-Windows fallbacks")
    def test_non_windows_helpers_are_safe(self):
        from dash import winutil
        winutil.setup_process()
        self.assertFalse(winutil.relaunch_as_admin(["--x"]))
        self.assertIsNone(winutil.startup_state())
        ok, msg = winutil.set_startup(True, False)
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main(verbosity=1)
