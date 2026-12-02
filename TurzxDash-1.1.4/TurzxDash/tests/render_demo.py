"""Headless render test: fake wallpaper + fake sensors + fixture skin -> PNGs in tests/out."""
import sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import numpy as np
from PIL import Image
from dash import rm_skin
from dash.config import Config
from dash.engine import Engine
from dash.sensors import FakeSensors
from dash.wallpaper import WallpaperInfo

out = ROOT / "tests" / "out"
out.mkdir(exist_ok=True)

# synthetic "wallpaper": colourful gradient with some shapes
w, h = 1920, 1080
yy, xx = np.mgrid[0:h, 0:w]
arr = np.stack([(xx / w * 255), (yy / h * 180 + 40), (255 - xx / w * 200)], axis=2).astype(np.uint8)
wall = Image.fromarray(arr, "RGB")

cfg = Config(out / "cfg.json")
cfg.data["auto_connect"] = False
fx = ROOT / "tests" / "fixtures"
cfg.data["rainmeter"]["settings_path"] = str(fx / "Rainmeter.ini")
cfg.data["rainmeter"]["skins_path"] = str(fx / "Skins")
eng = Engine(cfg, sensors=FakeSensors())
eng.wallpaper = WallpaperInfo(key="test", title="synthetic", kind="image", image=wall)
for _ in range(25):                       # warm history
    eng.sensors.snapshot()
eng.rm.refresh(cfg["rainmeter"], (1920, 1080), force=True)
print("active skins:", [a.label for a in eng.rm.active])

from dash.themes import all_themes
for name in ("Midnight", "Sunset", "Neon Grid", "Glass", "Terminal"):
    cfg.data["theme"] = name
    t0 = time.time()
    img = eng.compose(page=("panels", None))
    img.save(out / f"panels_{name.replace(' ', '_')}.png")
    print(f"{name}: panels {img.size} in {time.time()-t0:.2f}s")

cfg.data["theme"] = "Midnight"
# rainmeter fit page
active = eng.rm.active[0]
for _ in range(5):
    eng.sensors.snapshot()
    eng.compose(page=("rm_skin", active))
img = eng.compose(page=("rm_skin", active))
img.save(out / "rainmeter_fit.png")
img = eng.compose(page=("rm_desktop", None))
img.save(out / "rainmeter_desktop.png")
img = eng.compose(page=("wallpaper", None))
img.save(out / "wallpaper.png")
print("unsupported:", eng.unsupported)
print("notes:", eng.notes)
print("errors:", eng.errors)
# split mode (dashboard + rainmeter)
img = eng.compose(page=("split", None))
img.save(out / "split_landscape.png")
cfg.data["split"]["dashboard_first"] = False
eng.compose(page=("split", None)).save(out / "split_landscape_right.png")
cfg.data["split"]["dashboard_first"] = True
# portrait
cfg.data["orientation"] = 0
eng.compose(page=("split", None)).save(out / "split_portrait.png")
eng.compose(page=("panels", None)).save(out / "panels_portrait.png")
print("done")
