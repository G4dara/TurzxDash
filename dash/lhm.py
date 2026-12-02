"""In-process hardware sensors through LibreHardwareMonitor (pip package `HardwareMonitor`).

Gives GPU load/temp/clock/VRAM for NVIDIA, AMD and Intel, CPU package temperature, real CPU clocks and fan speeds
without starting any helper program (so nothing flashes). CPU temperature and fans need the app to run as
administrator (and, on recent versions, the free PawnIO driver: `winget install PawnIO`).
"""
from __future__ import annotations

import re
from typing import Any, Iterator, Optional

MB = 1024 * 1024


def _norm(value: Any, table: Optional[dict] = None) -> str:
    label = None
    if table is not None:
        try:
            label = table.get(value)
        except Exception:
            label = None
    if label is None:
        try:
            label = str(value)
        except Exception:
            label = ""
    return re.sub(r"[^a-z0-9]", "", str(label).lower())


def _walk(hw) -> Iterator[Any]:
    yield hw
    for sub in hw.SubHardware:
        yield from _walk(sub)


class LHMReader:
    def __init__(self) -> None:
        self.computer = None
        self.error = ""
        self._tables: tuple[Optional[dict], Optional[dict]] = (None, None)
        self._tried = False

    def _open(self) -> bool:
        if self._tried:
            return self.computer is not None
        self._tried = True
        try:
            from HardwareMonitor.Hardware import Computer  # type: ignore
        except Exception as exc:
            self.error = f"HardwareMonitor package not installed/usable ({type(exc).__name__}: {exc})"
            return False
        try:
            from HardwareMonitor import Util  # type: ignore
            self._tables = (getattr(Util, "SensorTypeString", None), getattr(Util, "HardwareTypeString", None))
        except Exception:
            pass
        try:
            comp = Computer()
            for prop in ("IsCpuEnabled", "IsGpuEnabled", "IsMotherboardEnabled", "IsControllerEnabled"):
                try:
                    setattr(comp, prop, True)
                except Exception:
                    pass
            comp.Open()
            self.computer = comp
            return True
        except Exception as exc:
            self.error = f"could not start sensor engine ({type(exc).__name__}: {exc})"
            return False

    def close(self) -> None:
        try:
            if self.computer is not None:
                self.computer.Close()
        except Exception:
            pass
        self.computer = None

    # ------------------------------------------------------------------
    def read(self, is_admin: bool) -> tuple[dict[str, Any], str]:
        if not self._open():
            return {}, self.error or "unavailable"
        assert self.computer is not None
        sensor_table, hw_table = self._tables
        cpu_temps: dict[str, float] = {}
        cpu_clocks: list[float] = []
        fans: list[tuple[str, float, bool]] = []     # (name, rpm, is_gpu)
        gpus: dict[str, dict[str, Any]] = {}
        count = 0
        try:
            for top in self.computer.Hardware:
                for hw in _walk(top):
                    try:
                        hw.Update()
                    except Exception:
                        continue
                    htype = _norm(hw.HardwareType, hw_table)
                    is_cpu = "cpu" in htype
                    is_gpu = "gpu" in htype
                    gid = str(hw.Identifier) if is_gpu else ""
                    if is_gpu:
                        gpus.setdefault(gid, {"vendor": htype, "name": str(hw.Name)})
                    for s in hw.Sensors:
                        value = s.Value
                        if value is None:
                            continue
                        count += 1
                        v = float(value)
                        kind = _norm(s.SensorType, sensor_table)
                        name = str(s.Name)
                        low = name.lower()
                        if kind == "temperature":
                            if is_cpu:
                                cpu_temps[low] = v
                            elif is_gpu:
                                g = gpus[gid]
                                if "core" in low and "hot" not in low:
                                    g["temp"] = v
                                elif "temp" not in g:
                                    g.setdefault("temp_any", v)
                        elif kind == "load" and is_gpu and low == "gpu core":
                            gpus[gid]["load"] = v
                        elif kind == "clock":
                            if is_cpu and low.startswith("core") and "effective" not in low:
                                cpu_clocks.append(v)
                            elif is_gpu and low == "gpu core":
                                gpus[gid]["clock"] = v
                        elif kind == "power" and is_gpu and ("package" in low or "power" in low):
                            gpus[gid].setdefault("power", v)
                        elif kind in ("smalldata", "data") and is_gpu:
                            if "memory used" in low:
                                gpus[gid]["mem_used"] = v * MB if v < 1e6 else v
                            elif "memory total" in low:
                                gpus[gid]["mem_total"] = v * MB if v < 1e6 else v
                        elif kind == "fan":
                            fans.append((low, v, is_gpu))
        except Exception as exc:
            return {}, f"read error ({type(exc).__name__}: {exc})"

        out: dict[str, Any] = {}
        # CPU temperature: package > Tctl/Tdie > average > hottest core > anything
        cpu_t: Optional[float] = None
        for key in cpu_temps:
            if "package" in key:
                cpu_t = cpu_temps[key]; break
        if cpu_t is None:
            for key in cpu_temps:
                if "tctl" in key or "tdie" in key:
                    cpu_t = cpu_temps[key]; break
        if cpu_t is None:
            for key in cpu_temps:
                if "average" in key:
                    cpu_t = cpu_temps[key]; break
        if cpu_t is None and cpu_temps:
            cores = [v for k, v in cpu_temps.items() if "core" in k or "ccd" in k]
            cpu_t = max(cores) if cores else max(cpu_temps.values())
        if cpu_t is not None and 0 < cpu_t < 125:
            out["cpu_temp"] = cpu_t
        if cpu_clocks:
            out["cpu_clock"] = sum(cpu_clocks) / len(cpu_clocks)

        # primary GPU: a discrete card (not Intel) with the most load, else the first one
        if gpus:
            ranked = sorted(gpus.values(), key=lambda g: ("intel" not in g["vendor"], g.get("load", 0.0)), reverse=True)
            g = ranked[0]
            if "load" in g: out["gpu"] = g["load"]
            t = g.get("temp", g.get("temp_any"))
            if t is not None: out["gpu_temp"] = t
            for src, dst in (("clock", "gpu_clock"), ("power", "gpu_power"), ("mem_used", "gpu_mem_used"),
                             ("mem_total", "gpu_mem_total")):
                if src in g: out[dst] = g[src]
            out["gpu_name"] = g.get("name")

        board = [(n, v) for n, v, is_gpu in fans if not is_gpu and v > 0]
        gpu_fans = [(n, v) for n, v, is_gpu in fans if is_gpu and v > 0]
        pick = next((v for n, v in board if "cpu" in n), None)
        if pick is None and board:
            pick = max(v for _, v in board)
        if pick is None and gpu_fans:
            pick = max(v for _, v in gpu_fans)
        if pick is not None:
            out["fan"] = pick

        notes = [f"OK, {count} sensors"]
        if "cpu_temp" not in out:
            notes.append("no CPU temperature" + ("" if is_admin else " - run as administrator")
                         + " (and install the PawnIO driver: winget install PawnIO)")
        if "fan" not in out:
            notes.append("no fan sensor found" + ("" if is_admin else " - needs administrator"))
        if "gpu" not in out:
            notes.append("no GPU load sensor")
        return out, "; ".join(notes)
