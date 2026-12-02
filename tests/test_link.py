"""ScreenLink: non-blocking submit, backoff, port-gone handling, recovery. Run: python tests/test_link.py"""
import sys, time, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))
import test_core  # noqa: F401  (pyserial stub)
from PIL import Image
from dash.link import ScreenLink


class Cfg(dict):
    def save(self): pass


class FakeDisplay:
    def __init__(self): self.connected = False; self.fail_connect = 0; self.hang = 0.0; self.fail_write = False; self.writes = 0
    def connect(self, port=None):
        if self.fail_connect: self.fail_connect -= 1; raise OSError("could not open port")
        self.connected = True; return port or "COM3"
    def disconnect(self): self.connected = False
    def set_brightness(self, v): pass
    def set_orientation(self, o): pass
    def screen_on(self): pass
    def screen_off(self): pass
    size = (480, 320)


def wait(cond, t=6.0):
    end = time.time() + t
    while time.time() < end:
        if cond(): return True
        time.sleep(0.02)
    return False


class T(unittest.TestCase):
    def make(self, ports=("COM3",)):
        cfg = Cfg(port="COM3", orientation=0, brightness=50)
        d = FakeDisplay()
        link = ScreenLink(cfg, display=d, list_ports=lambda: list(self.ports))
        self.ports = list(ports)
        link.start()
        self.addCleanup(link.stop)
        return link, d

    def test_connect_and_submit_never_blocks(self):
        import dash.transport as tr
        sent = []
        class S:
            def __init__(s, d): pass
            def send(s, f): sent.append(f); return 1000
            def reset(s): pass
        tr.FrameSender = S
        link, d = self.make()
        link.connect()
        self.assertTrue(wait(lambda: link.snapshot()["connected"]))
        t = time.time()
        for _ in range(500): link.submit(Image.new("RGB", (480, 320)))
        self.assertLess(time.time() - t, 0.5)
        self.assertTrue(wait(lambda: sent))

    def test_missing_port_waits_without_opening(self):
        link, d = self.make(ports=())
        link.connect()
        self.assertTrue(wait(lambda: "Waiting for" in link.snapshot()["message"]))
        self.assertFalse(d.connected)
        self.ports.append("COM3")
        self.assertTrue(wait(lambda: link.snapshot()["connected"], 8))

    def test_connect_failure_backs_off_then_recovers(self):
        link, d = self.make()
        d.fail_connect = 1
        link.connect()
        self.assertTrue(wait(lambda: link.snapshot()["errors"] == 1))
        self.assertIn("retrying", link.snapshot()["message"])
        self.assertTrue(wait(lambda: link.snapshot()["connected"], 8))
        self.assertEqual(link.snapshot()["reconnects"], 1)

    def test_write_error_closes_port(self):
        import dash.transport as tr
        class S:
            def __init__(s, d): pass
            def send(s, f): raise OSError("write timeout")
            def reset(s): pass
        tr.FrameSender = S
        link, d = self.make()
        link.connect()
        self.assertTrue(wait(lambda: link.snapshot()["connected"]))
        link.submit(Image.new("RGB", (480, 320)))
        self.assertTrue(wait(lambda: link.snapshot()["errors"] >= 1))
        self.assertFalse(d.connected)


if __name__ == "__main__":
    unittest.main(verbosity=1)
