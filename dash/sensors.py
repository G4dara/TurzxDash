"""Hardware readings. Everything degrades gracefully: a value we can't read is simply None.

Sources, best first (each fills only what is still missing):
  1. NVIDIA NVML (in-process, nvidia-ml-py) or nvidia-smi          -> GPU load / temp / VRAM / clock / power
  2. LibreHardwareMonitor library (in-process, `HardwareMonitor`)   -> CPU temp, fans, any-vendor GPU (admin for CPU/fans)
  3. Windows GPU-engine WMI counters (works on any language)         -> GPU load
  4. LibreHardwareMonitor / OpenHardwareMonitor app (WMI)            -> temps when one of those apps is open
  5. ACPI thermal zone (admin, few PCs)                              -> CPU temp
CPU / RAM / disk / network / battery / uptime come from psutil.
Nothing here opens a console window; helper programs run hidden and rarely.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Optional

import psutil

from . import proc

IS_WINDOWS = sys.platform.startswith("win")
HISTORY = 120


def is_admin() -> bool:
    if not IS_WINDOWS:
        return os.geteuid() == 0 if hasattr(os, "geteuid") else False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:
        return False


def find_nvidia_smi() -> Optional[str]:
    found = shutil.which("nvidia-smi")
    if found:
        return found
    for cand in (r"C:\Windows\System32\nvidia-smi.exe",
                 r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe"):
        if Path(cand).is_file():
            return cand
    return None


class Sensors:
    """Background poller. Call .snapshot() from any thread."""

    KEYS = (
        "cpu", "cpu_temp", "cpu_clock", "cpu_cores", "ram", "ram_used", "ram_total", "swap",
        "gpu", "gpu_temp", "gpu_mem_used", "gpu_mem_total", "gpu_mem", "gpu_clock", "gpu_power", "gpu_name",
        "disk", "disk_used", "disk_total", "disk_free", "disk_read", "disk_write",
        "net_down", "net_up", "battery", "plugged", "uptime", "fan",
    )
    SLOW_KEYS = ("cpu_temp", "cpu_clock", "gpu", "gpu_temp", "gpu_mem_used", "gpu_mem_total", "gpu_clock",
                 "gpu_power", "gpu_name", "fan")

    def __init__(self, disk_drive: str = "C:\\") -> None:
        self.disk_drive = disk_drive
        self._lock = threading.Lock()
        self._data: dict[str, Any] = {k: None for k in self.KEYS}
        self.history: dict[str, deque] = {k: deque(maxlen=HISTORY) for k in
                                          ("cpu", "ram", "gpu", "net_down", "net_up", "disk_read", "disk_write")}
        self._stop = threading.Event()
        self._last_net = psutil.net_io_counters()
        self._last_disk = psutil.disk_io_counters()
        self._last_t = time.time()
        self._slow: dict[str, Any] = {}
        self.diag: dict[str, str] = {}
        self.notes: list[str] = []
        psutil.cpu_percent(None)
        self._fast = threading.Thread(target=self._fast_loop, daemon=True, name="sensors-fast")
        self._slow_thread = threading.Thread(target=self._slow_loop, daemon=True, name="sensors-slow")

    def start(self) -> "Sensors":
        self._fast.start()
        self._slow_thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._data)

    def history_of(self, key: str) -> list[float]:
        with self._lock:
            return list(self.history.get(key, []))

    def diagnostics_text(self) -> str:
        snap = self.snapshot()
        lines = [f"Running as administrator: {'yes' if is_admin() else 'no'}"]
        lines += [f"{name}: {status}" for name, status in self.diag.items()]
        def show(label: str, key: str, unit: str = "") -> str:
            v = snap.get(key)
            return f"{label} {'--' if v is None else f'{v:.0f}{unit}'}"
        lines.append("Now: " + "  ".join([show("CPU", "cpu", "%"), show("CPU temp", "cpu_temp", "C"),
                                          show("GPU", "gpu", "%"), show("GPU temp", "gpu_temp", "C"),
                                          show("Fan", "fan", " rpm")]))
        return "\n".join(lines)

    # ------------------------------------------------------------------ fast: 1 s, no processes
    def _fast_loop(self) -> None:
        while not self._stop.is_set():
            started = time.time()
            try:
                self._poll_fast()
            except Exception:
                pass
            self._stop.wait(max(0.1, 1.0 - (time.time() - started)))

    def _poll_fast(self) -> None:
        now = time.time()
        dt = max(0.05, now - self._last_t)
        d: dict[str, Any] = {}
        d["cpu"] = psutil.cpu_percent(None)
        try:
            d["cpu_cores"] = psutil.cpu_percent(None, percpu=True)
        except Exception:
            d["cpu_cores"] = None
        try:
            freq = psutil.cpu_freq()
            d["cpu_clock"] = freq.current if freq else None
        except Exception:
            d["cpu_clock"] = None
        vm = psutil.virtual_memory()
        d["ram"], d["ram_used"], d["ram_total"] = vm.percent, vm.used, vm.total
        try:
            d["swap"] = psutil.swap_memory().percent
        except Exception:
            d["swap"] = None
        for drive in (self.disk_drive, os.environ.get("SystemDrive", "C:") + "\\", "/"):
            try:
                du = psutil.disk_usage(drive)
                d.update(disk=du.percent, disk_used=du.used, disk_total=du.total, disk_free=du.free)
                break
            except Exception:
                continue

        net = psutil.net_io_counters()
        d["net_down"] = max(0.0, (net.bytes_recv - self._last_net.bytes_recv) / dt)
        d["net_up"] = max(0.0, (net.bytes_sent - self._last_net.bytes_sent) / dt)
        self._last_net = net
        try:
            dio = psutil.disk_io_counters()
            d["disk_read"] = max(0.0, (dio.read_bytes - self._last_disk.read_bytes) / dt)
            d["disk_write"] = max(0.0, (dio.write_bytes - self._last_disk.write_bytes) / dt)
            self._last_disk = dio
        except Exception:
            pass
        try:
            bat = psutil.sensors_battery()
            d["battery"] = bat.percent if bat else None
            d["plugged"] = bat.power_plugged if bat else None
        except Exception:
            pass
        d["uptime"] = now - psutil.boot_time()
        self._last_t = now

        with self._lock:
            slow = self._slow
            for key in self.SLOW_KEYS:                    # slow-source values win, but never erase psutil's CPU clock
                if slow.get(key) is not None:
                    d[key] = slow[key]
                elif key != "cpu_clock":
                    d.setdefault(key, None)
            self._data.update(d)
            for key in self.history:
                value = self._data.get(key)
                if value is not None:
                    self.history[key].append(float(value))

    # ------------------------------------------------------------------ slow: sensors that need drivers/processes
    def _slow_loop(self) -> None:
        lhm = None
        if IS_WINDOWS:
            try:
                from .lhm import LHMReader
                lhm = LHMReader()
            except Exception as exc:
                self.diag["Built-in sensors"] = f"unavailable ({exc})"
        nvml = _Nvml()
        smi_path = find_nvidia_smi() if IS_WINDOWS or shutil.which("nvidia-smi") else None
        cache: dict[str, tuple[float, dict]] = {}

        def due(name: str, every: float) -> bool:
            last = cache.get(name, (0.0, {}))[0]
            return time.time() - last >= every

        def put(name: str, values: dict) -> None:
            cache[name] = (time.time(), values)

        def get(name: str) -> dict:
            return cache.get(name, (0.0, {}))[1]

        admin = is_admin()
        while not self._stop.is_set():
            try:
                # 1) NVIDIA
                nv: dict[str, Any] = {}
                if nvml.available:
                    nv = nvml.read()
                    self.diag["NVIDIA (NVML)"] = nvml.status
                elif smi_path and due("smi", 3.0):
                    put("smi", self._poll_smi(smi_path))
                    self.diag["NVIDIA (nvidia-smi)"] = "ok" if get("smi") else "no data"
                    nv = get("smi")
                elif smi_path:
                    nv = get("smi")

                # 2) in-process LibreHardwareMonitor
                lh: dict[str, Any] = {}
                if lhm is not None:
                    lh, status = lhm.read(admin)
                    self.diag["Built-in sensors (LibreHardwareMonitor)"] = status

                merged: dict[str, Any] = {}
                for src in (nv, lh):
                    for k, v in src.items():
                        if v is not None and merged.get(k) is None:
                            merged[k] = v

                # 3) GPU load on any language / any vendor via WMI performance counters
                if IS_WINDOWS and merged.get("gpu") is None:
                    if due("gpuwmi", 5.0):
                        put("gpuwmi", {"gpu": self._poll_gpu_wmi()})
                        self.diag["GPU counters (WMI)"] = "ok" if get("gpuwmi").get("gpu") is not None else "no data"
                    if get("gpuwmi").get("gpu") is not None:
                        merged["gpu"] = get("gpuwmi")["gpu"]

                # 4) a running LibreHardwareMonitor / OpenHardwareMonitor app
                if IS_WINDOWS and (merged.get("cpu_temp") is None or merged.get("fan") is None
                                   or merged.get("gpu_temp") is None):
                    if due("hwapp", 8.0):
                        put("hwapp", self._poll_hwapp())
                    for k, v in get("hwapp").items():
                        if v is not None and merged.get(k) is None:
                            merged[k] = v

                # 5) ACPI (rare)
                if IS_WINDOWS and merged.get("cpu_temp") is None and admin:
                    if due("acpi", 30.0):
                        put("acpi", {"cpu_temp": self._poll_acpi_temp()})
                    if get("acpi").get("cpu_temp") is not None:
                        merged["cpu_temp"] = get("acpi")["cpu_temp"]

                if merged.get("gpu_mem_used") and merged.get("gpu_mem_total"):
                    merged["gpu_mem"] = 100.0 * merged["gpu_mem_used"] / merged["gpu_mem_total"]

                if not IS_WINDOWS:
                    temps = getattr(psutil, "sensors_temperatures", lambda: {})()
                    for name in ("coretemp", "k10temp", "cpu_thermal", "zenpower"):
                        if temps.get(name):
                            merged.setdefault("cpu_temp", temps[name][0].current)
                            break
                    fans = getattr(psutil, "sensors_fans", lambda: {})()
                    for entries in fans.values():
                        if entries:
                            merged.setdefault("fan", entries[0].current)
                            break
                self._slow = merged
            except Exception as exc:
                self.diag["Sensor loop"] = f"error: {type(exc).__name__}: {exc}"
            self._stop.wait(2.0)
        if lhm is not None:
            lhm.close()

    # ------------------------------------------------------------------ individual sources
    def _poll_smi(self, path: str) -> dict[str, Any]:
        text = proc.run([path, "--query-gpu=utilization.gpu,temperature.gpu,memory.used,memory.total,clocks.gr,power.draw,name",
                         "--format=csv,noheader,nounits"], 4.0).strip().splitlines()
        if not text:
            return {}
        parts = [p.strip() for p in text[0].split(",")]

        def num(i: int) -> Optional[float]:
            try:
                return float(parts[i])
            except (IndexError, ValueError):
                return None
        mib = 1024 * 1024
        return {
            "gpu": num(0), "gpu_temp": num(1),
            "gpu_mem_used": num(2) * mib if num(2) is not None else None,
            "gpu_mem_total": num(3) * mib if num(3) is not None else None,
            "gpu_clock": num(4), "gpu_power": num(5), "gpu_name": parts[6] if len(parts) > 6 else None,
        }

    def _poll_gpu_wmi(self) -> Optional[float]:
        """Task-Manager-style GPU load: the busiest engine type. Class names are not translated, unlike Get-Counter paths."""
        script = (
            "try{$s=Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine -ErrorAction Stop;"
            "$g=$s|Group-Object {($_.Name -split 'engtype_')[-1]}|ForEach-Object{($_.Group|Measure-Object UtilizationPercentage -Sum).Sum};"
            "[math]::Min(100,($g|Measure-Object -Maximum).Maximum)}catch{}"
        )
        try:
            return float(proc.powershell(script, 10.0).strip().replace(",", "."))
        except ValueError:
            return None

    def _poll_hwapp(self) -> dict[str, Any]:
        script = (
            "foreach($ns in 'root/LibreHardwareMonitor','root/OpenHardwareMonitor'){"
            "try{$s=Get-CimInstance -Namespace $ns -ClassName Sensor -ErrorAction Stop;"
            "if($s){$s|Select-Object Name,SensorType,Value,Identifier|ConvertTo-Json -Compress;break}}catch{}}"
        )
        raw = proc.powershell(script).strip()
        if not raw:
            self.diag["LibreHardwareMonitor app (WMI)"] = "not running"
            return {}
        try:
            rows = json.loads(raw)
        except ValueError:
            return {}
        if isinstance(rows, dict):
            rows = [rows]
        out: dict[str, Any] = {}
        for row in rows:
            name = str(row.get("Name", "")).lower()
            ident = str(row.get("Identifier", "")).lower()
            kind = str(row.get("SensorType", "")).lower()
            value = row.get("Value")
            if value is None:
                continue
            is_gpu, is_cpu = "gpu" in ident, "cpu" in ident
            if kind == "temperature":
                if is_cpu and ("package" in name or "tctl" in name or "cpu" in name):
                    out.setdefault("cpu_temp", value)
                elif is_gpu and "core" in name:
                    out.setdefault("gpu_temp", value)
            elif kind == "load" and is_gpu and name == "gpu core":
                out.setdefault("gpu", value)
            elif kind == "fan" and value > 0:
                out.setdefault("fan", value)
        self.diag["LibreHardwareMonitor app (WMI)"] = "ok" if out else "running, no matching sensors"
        return out

    def _poll_acpi_temp(self) -> Optional[float]:
        script = (
            "try{$t=Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature -ErrorAction Stop|"
            "Select-Object -First 1;[math]::Round(($t.CurrentTemperature/10)-273.15,1)}catch{}"
        )
        try:
            value = float(proc.powershell(script).strip().replace(",", "."))
            return value if 0 < value < 120 else None
        except ValueError:
            return None


class _Nvml:
    """NVIDIA Management Library through nvidia-ml-py: in-process, no processes spawned."""

    def __init__(self) -> None:
        self.available = False
        self.status = "not installed"
        self._h = None
        self._lib = None
        if not IS_WINDOWS:
            return
        try:
            import pynvml  # type: ignore
            pynvml.nvmlInit()
            if pynvml.nvmlDeviceGetCount() < 1:
                self.status = "no NVIDIA GPU"
                return
            self._lib = pynvml
            self._h = pynvml.nvmlDeviceGetHandleByIndex(0)
            self.available = True
            self.status = "ok"
        except Exception as exc:
            self.status = f"unavailable ({type(exc).__name__})"

    def read(self) -> dict[str, Any]:
        n, h = self._lib, self._h
        out: dict[str, Any] = {}
        try:
            out["gpu"] = float(n.nvmlDeviceGetUtilizationRates(h).gpu)
        except Exception:
            pass
        try:
            out["gpu_temp"] = float(n.nvmlDeviceGetTemperature(h, n.NVML_TEMPERATURE_GPU))
        except Exception:
            pass
        try:
            mem = n.nvmlDeviceGetMemoryInfo(h)
            out["gpu_mem_used"], out["gpu_mem_total"] = float(mem.used), float(mem.total)
        except Exception:
            pass
        try:
            out["gpu_clock"] = float(n.nvmlDeviceGetClockInfo(h, n.NVML_CLOCK_GRAPHICS))
        except Exception:
            pass
        try:
            out["gpu_power"] = n.nvmlDeviceGetPowerUsage(h) / 1000.0
        except Exception:
            pass
        try:
            name = n.nvmlDeviceGetName(h)
            out["gpu_name"] = name.decode() if isinstance(name, bytes) else str(name)
        except Exception:
            pass
        self.status = "ok" if out else "no data"
        return out


class FakeSensors(Sensors):
    """Deterministic, moving numbers for previews and tests."""

    def __init__(self) -> None:
        super().__init__()
        self._t = 0.0

    def start(self) -> "FakeSensors":
        return self

    def snapshot(self) -> dict[str, Any]:
        import math
        self._t += 0.7
        t = self._t
        d = {k: None for k in self.KEYS}
        d.update(
            cpu=45 + 35 * math.sin(t / 3), cpu_temp=58 + 8 * math.sin(t / 5), cpu_clock=3600 + 400 * math.sin(t),
            cpu_cores=[30 + 30 * math.sin(t / 2 + i) for i in range(8)],
            ram=62 + 5 * math.sin(t / 7), ram_used=9.9e9, ram_total=16e9, swap=12,
            gpu=60 + 30 * math.sin(t / 4), gpu_temp=66 + 6 * math.sin(t / 6), gpu_mem=48,
            gpu_mem_used=3.8e9, gpu_mem_total=8e9, gpu_clock=1750, gpu_power=140, gpu_name="Demo GPU",
            disk=71, disk_used=710e9, disk_total=1e12, disk_free=290e9, disk_read=2.1e6, disk_write=0.8e6,
            net_down=max(0, 2.4e6 + 2e6 * math.sin(t)), net_up=max(0, 3.1e5 + 2e5 * math.sin(t / 2)),
            battery=84, plugged=False, uptime=93784, fan=1450,
        )
        for key in self.history:
            self.history[key].append(float(d.get(key) or 0))
        return d
