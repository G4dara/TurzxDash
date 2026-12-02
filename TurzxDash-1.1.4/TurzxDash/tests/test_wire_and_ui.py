"""Wire-level check with a fake serial port + UI smoke test with a stubbed tkinter."""
import sys, types, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import test_core  # noqa: F401  (installs the pyserial stub when needed)
from PIL import Image
from turzx_protocol import TurzxDisplay, Command
from dash.transport import FrameSender


class FakeSerial:
    is_open = True
    def __init__(self): self.log = []
    def write(self, data): self.log.append(bytes(data)); return len(data)
    def flush(self): pass


def make_display():
    d = TurzxDisplay()
    d.serial = FakeSerial()
    return d


class WireTests(unittest.TestCase):
    def test_first_frame_full_then_deltas(self):
        d = make_display()
        sender = FrameSender(d)
        frame = Image.new("RGB", (480, 320), (30, 30, 60))
        sender.send(frame)
        total = sum(len(x) for x in d.serial.log)
        self.assertGreaterEqual(total, 480 * 320 * 2)                    # a whole frame went out
        # bitmap commands present (6-byte commands ending in 197)
        cmds = [x for x in d.serial.log if len(x) == 6 and x[5] == int(Command.DISPLAY_BITMAP)]
        self.assertEqual(len(cmds), 10)                                  # 5 bands of 64 rows for the edge strip + 5 for the main block

        d.serial.log.clear()
        sender.send(frame)                                               # identical -> nothing sent
        self.assertEqual(sum(len(x) for x in d.serial.log), 0)

        changed = frame.copy(); changed.paste((255, 255, 255), (40, 40, 100, 70))
        sender.send(changed)
        small = sum(len(x) for x in d.serial.log)
        self.assertGreater(small, 0)
        self.assertLess(small, 480 * 320 * 2 * 0.15)                     # only the changed tiles


class UiSmokeTest(unittest.TestCase):
    def test_app_builds_and_ticks_with_stub_tk(self):
        tk = mock.MagicMock(name="tkinter")
        ttk = mock.MagicMock(name="ttk")
        tk.ttk = ttk
        tk.TclError = Exception
        imagetk = types.ModuleType("PIL.ImageTk")
        imagetk.PhotoImage = lambda im: object()
        with mock.patch.dict(sys.modules, {"tkinter": tk, "tkinter.ttk": ttk, "tkinter.colorchooser": mock.MagicMock(),
                                           "tkinter.filedialog": mock.MagicMock(), "tkinter.messagebox": mock.MagicMock(),
                                           "PIL.ImageTk": imagetk}):
            import importlib
            sys.modules.pop("dash.ui", None)
            ui = importlib.import_module("dash.ui")
            from dash.config import Config
            from dash.engine import Engine
            from dash.sensors import FakeSensors
            import tempfile
            with tempfile.TemporaryDirectory() as dd:
                cfg = Config(Path(dd) / "c.json")
                cfg.data["auto_connect"] = False
                eng = Engine(cfg, sensors=FakeSensors())
                eng.last_frame = Image.new("RGB", (480, 320))
                root = mock.MagicMock()
                app = ui.App(root, cfg, eng)
                app._tick()
                app._pages_changed()
                app._skins_changed()
                app._opacity_changed("120")
                self.assertEqual(cfg["theme_overrides"]["card"][3], 120)
                app._set_override("accent", "#123456")
                self.assertEqual(cfg["theme_overrides"]["accent"], "#123456")


if __name__ == "__main__":
    unittest.main(verbosity=1)
