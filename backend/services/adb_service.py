from __future__ import annotations

import re
import shutil
import subprocess
import threading
import uuid
import os
from pathlib import Path

from backend.config import get_settings
from backend.services.file_service import commit_without_overwrite

_SERIAL = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_PACKAGE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+$")
_FILENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
_scrcpy_lock = threading.Lock()
_scrcpy_processes: dict[str, subprocess.Popen] = {}


def _adb_executable() -> str:
    executable = get_settings().adb_path
    found = shutil.which(executable)
    if found:
        return found
    if Path(executable).is_file():
        return str(Path(executable).resolve())
    raise RuntimeError("ADB was not found. Install Android Platform Tools and set ADB_PATH if needed.")


def _run(args: list[str], timeout: int = 8) -> str:
    try:
        completed = subprocess.run([_adb_executable(), *args], capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("ADB did not respond in time.") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise RuntimeError(detail[-500:] or "ADB command failed.")
    return completed.stdout.strip()


def validate_serial(serial: str) -> str:
    if not _SERIAL.fullmatch(serial):
        raise ValueError("Invalid ADB device identifier.")
    return serial


def list_devices() -> list[dict]:
    output = _run(["devices", "-l"])
    result: list[dict] = []
    for line in output.splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 2 and _SERIAL.fullmatch(fields[0]):
            result.append({"serial": fields[0], "state": fields[1], "details": " ".join(fields[2:])})
    return result


def _device(serial: str, args: list[str], timeout: int = 8) -> str:
    serial = validate_serial(serial)
    return _run(["-s", serial, *args], timeout)


def _shell(serial: str, args: list[str], timeout: int = 8) -> str:
    return _device(serial, ["shell", *args], timeout)


def _resolution(serial: str) -> tuple[int, int]:
    output = _shell(serial, ["wm", "size"])
    matches = re.findall(r"(\d+)x(\d+)", output)
    if not matches:
        raise RuntimeError("Could not read the phone screen dimensions.")
    width, height = (int(part) for part in matches[-1])
    if width > 20000 or height > 20000:
        raise RuntimeError("The phone reported an unsupported screen size.")
    return width, height


def status() -> dict:
    devices = list_devices()
    active = [device for device in devices if device["state"] == "device"]
    return {"connected": bool(active), "devices": devices, "active_serial": active[0]["serial"] if active else None}


def device_info(serial: str) -> dict:
    model = _shell(serial, ["getprop", "ro.product.model"])
    release = _shell(serial, ["getprop", "ro.build.version.release"])
    battery_output = _shell(serial, ["dumpsys", "battery"])
    match = re.search(r"level:\s*(\d+)", battery_output)
    charging = bool(re.search(r"status:\s*(?:2|5)\b", battery_output))
    width, height = _resolution(serial)
    return {"serial": validate_serial(serial), "model": model or "Android device", "android_version": release or "Unknown", "battery_percent": int(match.group(1)) if match else None, "charging": charging, "display": {"width": width, "height": height}}


def tap(serial: str, x: int, y: int) -> dict:
    width, height = _resolution(serial)
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError("Tap coordinates are outside the phone display.")
    _shell(serial, ["input", "tap", str(x), str(y)])
    return {"x": x, "y": y}


def swipe(serial: str, x1: int, y1: int, x2: int, y2: int, duration_ms: int) -> dict:
    width, height = _resolution(serial)
    if any(not (0 <= x < width and 0 <= y < height) for x, y in ((x1, y1), (x2, y2))):
        raise ValueError("Swipe coordinates are outside the phone display.")
    if not 50 <= duration_ms <= 5000:
        raise ValueError("Swipe duration must be between 50 and 5,000 ms.")
    _shell(serial, ["input", "swipe", str(x1), str(y1), str(x2), str(y2), str(duration_ms)])
    return {"duration_ms": duration_ms}


def type_text(serial: str, text: str) -> dict:
    if not text or len(text) > 500 or not re.fullmatch(r"[A-Za-z0-9 .,!?@_+\-\n]+", text):
        raise ValueError("Android text can contain letters, numbers, spaces, and . , ! ? @ _ + - only.")
    encoded = text.replace(" ", "%s").replace("\n", "%s")
    _shell(serial, ["input", "text", encoded])
    return {"characters": len(text)}


def navigation(serial: str, action: str) -> dict:
    key_codes = {"back": "4", "home": "3", "recents": "187"}
    if action not in key_codes:
        raise ValueError("Navigation action must be back, home, or recents.")
    _shell(serial, ["input", "keyevent", key_codes[action]])
    return {"action": action}


def open_app(serial: str, package: str) -> dict:
    allowed = get_settings().android_package_allowlist()
    if not _PACKAGE.fullmatch(package) or package not in allowed:
        raise ValueError("That package is not in ALLOWED_ANDROID_PACKAGES.")
    _shell(serial, ["monkey", "-p", package, "1"], timeout=12)
    return {"package": package}


def push_file(serial: str, source: Path, filename: str) -> dict:
    if not _FILENAME.fullmatch(filename) or filename in {".", ".."}:
        raise ValueError("Unsupported filename.")
    _device(serial, ["push", str(source.resolve()), f"/sdcard/Download/{filename}"], timeout=60)
    return {"filename": filename, "destination": "/sdcard/Download"}


def pull_file(serial: str, filename: str, destination: Path) -> dict:
    if not _FILENAME.fullmatch(filename) or filename in {".", ".."}:
        raise ValueError("Unsupported filename.")
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError("A file with that name already exists in the selected folder.")
    temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.pull")
    try:
        _device(serial, ["pull", f"/sdcard/Download/{filename}", str(temporary)], timeout=60)
        if not temporary.is_file():
            raise RuntimeError("ADB completed without creating the requested local file.")
        commit_without_overwrite(temporary, destination)
        return {"filename": filename, "size": destination.stat().st_size}
    except FileExistsError as exc:
        raise FileExistsError("A file with that name already exists in the selected folder.") from exc
    finally:
        temporary.unlink(missing_ok=True)


def start_scrcpy(serial: str) -> dict:
    serial = validate_serial(serial)
    executable = get_settings().scrcpy_path
    resolved = shutil.which(executable) or (str(Path(executable).resolve()) if Path(executable).is_file() else None)
    if not resolved:
        raise RuntimeError("scrcpy was not found. Install scrcpy and set SCRCPY_PATH if needed.")
    with _scrcpy_lock:
        current = _scrcpy_processes.get(serial)
        if current is not None and current.poll() is None:
            return {"serial": serial, "status": "already_running"}
        try:
            process = subprocess.Popen([resolved, "-s", serial], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
        except OSError as exc:
            raise RuntimeError(f"Could not launch scrcpy: {exc}") from exc
        _scrcpy_processes[serial] = process
    return {"serial": serial, "status": "started", "mode": "native_window"}
