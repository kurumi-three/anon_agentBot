"""Read-only system metrics for get_system_status (decision 0022).

psutil is optional: without it every reading is None and the tool says so.
Each reading fails on its own; nothing here changes the system.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class Battery:
    percent: float
    plugged: bool


def available() -> bool:
    try:
        import psutil  # noqa: F401
    except ImportError:
        return False
    return True


def boot_time() -> Optional[datetime]:
    try:
        import psutil
        return datetime.fromtimestamp(psutil.boot_time()).astimezone()
    except Exception:  # noqa: BLE001
        return None


def cpu_percent() -> Optional[float]:
    """CPU load since the last reading; never blocks the tool loop."""
    try:
        import psutil
        return float(psutil.cpu_percent(interval=None))
    except Exception:  # noqa: BLE001
        return None


def memory() -> Optional[tuple[float, int]]:
    """(percent used, total bytes)."""
    try:
        import psutil
        mem = psutil.virtual_memory()
        return float(mem.percent), int(mem.total)
    except Exception:  # noqa: BLE001
        return None


def system_disk() -> Optional[tuple[float, int]]:
    """(percent used, free bytes) of the disk holding the home directory."""
    try:
        import psutil
        disk = psutil.disk_usage(str(Path.home().anchor or "/"))
        return float(disk.percent), int(disk.free)
    except Exception:  # noqa: BLE001
        return None


def battery() -> Optional[Battery]:
    try:
        import psutil
        batt = psutil.sensors_battery()
    except Exception:  # noqa: BLE001
        return None
    return Battery(float(batt.percent), bool(batt.power_plugged)) if batt is not None else None
