"""Run:  python tests/test_core.py   (plain unittest, no display or hardware needed)"""
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


# pyserial may be missing where tests run (it is only needed to talk to the real screen)
try:
    import serial  # noqa: F401
except ImportError:
    import types
    _serial = types.ModuleType("serial")
    _serial.Serial = object
    _serial.SerialException = Exception
    _serial.SerialTimeoutException = Exception
    _tools = types.ModuleType("serial.tools")
    _lp = types.ModuleType("serial.tools.list_ports")
    _lp.comports = lambda: []
    _tools.list_ports = _lp
    _serial.tools = _tools
    sys.modules.update({"serial": _serial, "serial.tools": _tools, "serial.tools.list_ports": _lp})

import numpy as np
from PIL import Image

from dash import rm_skin, wallpaper
from dash.config import Config, DEFAULTS, merge
from dash.rm_formula import evaluate, try_evaluate
from dash.rm_ini import VarContext, load_ini
from dash.sensors import FakeSensors
from dash.themes import all_themes, get_theme
from dash.transport import dirty_tile_rectangles

FIX = ROOT / "tests" / "fixtures"


class FormulaTests(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(evaluate("1+2*3"), 7)
        self.assertEqual(evaluate("(1+2)*3"), 9)
        self.assertEqual(evaluate("2^3"), 8)
        self.assertEqual(evaluate("10 % 4"), 2)
        self.assertEqual(evaluate("-3 + 5"), 2)

    def test_ternary_and_logic(self):
        self.assertEqual(evaluate("(5 > 3) ? 10 : 20"), 10)
        self.assertEqual(evaluate("(5 < 3) ? 10 : 20"), 20)
        self.assertEqual(evaluate("1 && 0"), 0)
        self.assertEqual(evaluate("1 || 0"), 1)
        self.assertEqual(evaluate("3 = 3"), 1)
        self.assertEqual(evaluate("3 <> 3"), 0)

    def test_functions(self):
        self.assertEqual(evaluate("Max(2, 9, 4)"), 9)
        self.assertEqual(evaluate("Round(2.5)"), 3)
        self.assertAlmostEqual(evaluate("Sin(0)"), 0)
        self.assertEqual(evaluate("Clamp(15, 0, 10)"), 10)
        self.assertEqual(evaluate("0x10"), 16)

    def test_bad_input_does_not_raise(self):
        self.assertEqual(try_evaluate("1 +", 42), 42)
        self.assertEqual(try_evaluate("foo(1)", 7), 7)
        self.assertEqual(try_evaluate("1/0"), 0)


class IniTests(unittest.TestCase):
    def test_include_variables_and_styles(self):
        ctx = VarContext({"@": str(FIX / "Skins/Demo/@Resources") + "/", "CURRENTPATH": str(FIX / "Skins/Demo") + "/"})
        ini = load_ini(FIX / "Skins/Demo/System.ini", ctx)
        self.assertEqual(ctx.expand("#Accent#"), "0,229,255,255")      # came from @Include
        self.assertEqual(ctx.expand("#Width#"), "260")
        self.assertIsNotNone(ini.section("MeasureCPU"))

    def test_case_insensitive_and_nested_vars(self):
        ctx = VarContext({})
        ctx.set("A", "#b#")
        ctx.set("B", "7")
        self.assertEqual(ctx.expand("x#a#y"), "x7y")


class SkinTests(unittest.TestCase):
    def setUp(self):
        self.skin = rm_skin.Skin(FIX / "Skins/Demo/System.ini", FIX / "Skins", {}, (1920, 1080))
        self.sensors = FakeSensors()

    def test_measures(self):
        snap = self.sensors.snapshot()
        self.skin.update(snap, datetime(2026, 11, 3, 14, 5, 9))
        m = self.skin.measures
        self.assertEqual(m["MeasureTime"].string, "14:05")
        self.assertAlmostEqual(m["MeasureCPU"].value, snap["cpu"])
        self.assertEqual(m["MeasureRAM"].max, snap["ram_total"])
        self.assertEqual(m["MeasureSecs"].value, 14 * 3600 + 5 * 60 + 9)
        expected = 100 if snap["cpu"] > 50 else snap["cpu"] * 2
        self.assertAlmostEqual(m["MeasureCalc"].value, expected)
        # plugin measure guessed from its name/options
        self.assertAlmostEqual(m["MeasureGPUTemp"].value, snap["gpu_temp"])

    def test_layout_relative_positions(self):
        self.skin.update(self.sensors.snapshot())
        bx, by, bw, bh = self.skin.layout()
        title = self.skin.meter_rects["title"]
        clock = self.skin.meter_rects["clock"]
        self.assertAlmostEqual(title[1], clock[1] + clock[3] + 50, delta=0.01)   # Y=50R
        cpu_label = self.skin.meter_rects["cpulabel"]
        cpu_value = self.skin.meter_rects["cpuvalue"]
        self.assertAlmostEqual(cpu_value[1], cpu_label[1], delta=0.01)           # Y=0r
        self.assertGreater(bw, 100)

    def test_draw_produces_pixels(self):
        self.skin.update(self.sensors.snapshot())
        self.skin.layout()
        img = self.skin.draw(2.0)
        self.assertEqual(img.mode, "RGBA")
        self.assertGreater(np.asarray(img)[..., 3].max(), 0)

    def test_unsupported_is_reported_not_fatal(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "Skins" / "X"
            root.mkdir(parents=True)
            (root / "a.ini").write_text("[M]\nMeasure=WebParser\nURL=http://x\n[T]\nMeter=Bitmap\nMeasureName=M\n")
            skin = rm_skin.Skin(root / "a.ini", Path(d) / "Skins")
            skin.update(self.sensors.snapshot())
            skin.layout()
            skin.draw(1.0)
            joined = " ".join(skin.unsupported)
            self.assertIn("webparser", joined.lower())
            self.assertIn("bitmap", joined.lower())

    def test_active_skin_discovery(self):
        active, gvars = rm_skin.list_active_skins(FIX / "Rainmeter.ini", FIX / "Skins")
        self.assertEqual([a.config for a in active], ["Demo"])
        self.assertEqual(active[0].ini_file.name, "System.ini")
        self.assertIn("globalaccent", gvars)


class WallpaperTests(unittest.TestCase):
    def _make_we(self, root: Path, kind: str):
        install = root / "steamapps" / "common" / "wallpaper_engine"
        proj = root / "steamapps" / "workshop" / "content" / "431960" / "1234"
        install.mkdir(parents=True)
        proj.mkdir(parents=True)
        Image.new("RGB", (64, 48), (200, 30, 30)).save(proj / "preview.png")
        meta = {"title": "Test Wall", "type": kind, "preview": "preview.png"}
        if kind == "video":
            import cv2
            writer = cv2.VideoWriter(str(proj / "v.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), 10, (64, 48))
            for i in range(20):
                writer.write(np.full((48, 64, 3), (i * 10 % 255, 100, 50), dtype=np.uint8))
            writer.release()
            meta["file"] = "v.mp4"
        else:
            meta["file"] = "scene.pkg"
        (proj / "project.json").write_text(json.dumps(meta))
        cfg = {"steamuser": {"general": {"wallpaperconfig": {"selectedwallpapers": {
            "Monitor0": {"file": str(proj / "project.json")}}}}}}
        (install / "config.json").write_text(json.dumps(cfg))
        return install, proj

    def test_detect_scene_via_config_json(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            install, proj = self._make_we(root, "scene")
            with mock.patch.object(wallpaper, "_steam_libraries", return_value=[root]):
                found = wallpaper.detect_wallpaper_engine(0)
                self.assertIsNotNone(found)
                self.assertEqual(found[0], proj / "project.json")
                info = wallpaper.resolve({"source": "auto", "monitor": 0, "video_position": 0.1})
                self.assertEqual(info.kind, "scene")
                self.assertEqual(info.title, "Test Wall")
                self.assertIsNotNone(info.image)
                self.assertIn("preview", info.note)

    def test_video_wallpaper_gives_still_frame(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self._make_we(root, "video")
            with mock.patch.object(wallpaper, "_steam_libraries", return_value=[root]):
                info = wallpaper.resolve({"source": "wallpaper_engine", "monitor": 0, "video_position": 0.5})
                self.assertEqual(info.kind, "video")
                self.assertIsNotNone(info.image)
                self.assertEqual(info.image.size, (64, 48))

    def test_playlist_items_and_relative_paths(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            install, proj = self._make_we(root, "scene")
            cfg = {"x": {"selectedwallpapers": {"Monitor0": {"playlist": {"items": [
                "..\\..\\workshop\\content\\431960\\1234\\project.json"]}}}}}
            (install / "config.json").write_text(json.dumps(cfg))
            with mock.patch.object(wallpaper, "_steam_libraries", return_value=[root]):
                found = wallpaper.detect_wallpaper_engine(0)
                self.assertIsNotNone(found)
                self.assertEqual(found[0].name, "project.json")

    def test_custom_file_and_fit(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.png"
            Image.new("RGB", (1000, 400), (10, 200, 10)).save(p)
            info = wallpaper.resolve({"source": "custom", "custom_path": str(p), "monitor": 0})
            self.assertEqual(info.kind, "image")
            for fit in ("cover", "contain", "stretch"):
                out = wallpaper.fit_wallpaper(info.image, (480, 320), fit, dim=0.3, blur=2)
                self.assertEqual(out.size, (480, 320))
            self.assertEqual(wallpaper.fit_wallpaper(None, (480, 320)).size, (480, 320))

    def test_missing_wallpaper_engine_falls_back_cleanly(self):
        with mock.patch.object(wallpaper, "_steam_libraries", return_value=[]):
            info = wallpaper.resolve({"source": "auto", "monitor": 0})
            self.assertIsNone(info.image)          # nothing found; no crash


class TransportTests(unittest.TestCase):
    def test_only_changed_region_is_sent(self):
        a = Image.new("RGB", (480, 320), (20, 20, 20))
        b = a.copy()
        b.paste((255, 255, 255), (100, 100, 160, 140))
        rects, area = dirty_tile_rectangles(a, b)
        self.assertTrue(rects)
        self.assertLess(area, 480 * 320 * 0.1)
        l = min(r[0] for r in rects); t = min(r[1] for r in rects)
        r_ = max(r[2] for r in rects); b_ = max(r[3] for r in rects)
        self.assertTrue(l <= 100 and t <= 100 and r_ >= 160 and b_ >= 140)    # change fully covered
        same, area0 = dirty_tile_rectangles(a, a)
        self.assertEqual((same, area0), ([], 0))


class ConfigThemeTests(unittest.TestCase):
    def test_config_roundtrip_and_merge(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Config(Path(d) / "c.json")
            cfg["theme"] = "Sunset"
            cfg["panels"]["gpu"] = False
            cfg.save()
            again = Config(Path(d) / "c.json")
            self.assertEqual(again["theme"], "Sunset")
            self.assertFalse(again["panels"]["gpu"])
            self.assertTrue(again["panels"]["cpu"])            # defaults fill in missing keys
        self.assertEqual(merge({"a": {"b": 1, "c": 2}}, {"a": {"b": 9}}), {"a": {"b": 9, "c": 2}})

    def test_themes(self):
        themes = all_themes()
        self.assertIn("Midnight", themes)
        self.assertGreaterEqual(len(themes), 8)
        t = get_theme("Nope", {"accent": "#ff0000"})
        self.assertEqual(t["accent"], "#ff0000")


if __name__ == "__main__":
    unittest.main(verbosity=1)
