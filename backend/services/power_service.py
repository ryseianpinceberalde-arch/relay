from __future__ import annotations

import ctypes
import platform
import subprocess


def request_power_action(action: str) -> dict:
    if platform.system() != "Windows":
        raise RuntimeError("PC power commands are supported only on Windows.")
    if action == "lock":
        if not ctypes.windll.user32.LockWorkStation():
            raise RuntimeError("Windows could not lock the workstation.")
        return {"action": action, "status": "executed"}
    if action == "sleep":
        result = ctypes.windll.powrprof.SetSuspendState(False, False, False)
        if not result:
            raise RuntimeError("Windows could not enter sleep. Check power policy and permissions.")
        return {"action": action, "status": "executed"}
    if action in {"shutdown", "restart"}:
        mode = "/s" if action == "shutdown" else "/r"
        completed = subprocess.run(["shutdown", mode, "/t", "30", "/c", "Remote request; can be cancelled from the dashboard."], capture_output=True, text=True, timeout=5, check=False)
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.strip() or "Windows rejected the power request.")
        return {"action": action, "status": "scheduled", "delay_seconds": 30}
    if action == "cancel":
        completed = subprocess.run(["shutdown", "/a"], capture_output=True, text=True, timeout=5, check=False)
        if completed.returncode != 0:
            raise RuntimeError("There is no pending shutdown or restart to cancel.")
        return {"action": action, "status": "cancelled"}
    raise ValueError("Unsupported power action.")
