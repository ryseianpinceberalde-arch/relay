from __future__ import annotations

import platform
import time

import psutil

from backend.services.mouse_service import screen_size


def system_info() -> dict:
    boot = psutil.boot_time()
    battery = None
    try:
        data = psutil.sensors_battery()
        if data is not None:
            battery = {"percent": round(data.percent), "plugged_in": data.power_plugged}
    except (AttributeError, OSError):
        pass
    try:
        width, height = screen_size()
    except Exception:
        width, height = None, None
    return {
        "hostname": platform.node(),
        "platform": platform.platform(),
        "processor": platform.processor() or "Not reported",
        "cpu_percent": psutil.cpu_percent(interval=None),
        "memory_percent": psutil.virtual_memory().percent,
        "uptime_seconds": max(0, int(time.time() - boot)),
        "battery": battery,
        "display": {"width": width, "height": height},
        "power_status": "online",
    }
