from __future__ import annotations

import os
from ctypes import POINTER, Structure, Union, byref, c_size_t, c_ushort, c_ulong, sizeof

ALLOWED_KEYS = {
    "enter", "backspace", "tab", "escape", "space", "delete", "insert", "home", "end", "pageup", "pagedown",
    "up", "down", "left", "right", "shift", "ctrl", "alt", "win", "capslock", "printscreen", "pause",
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
    "volumeup", "volumedown", "volumemute", "playpause", "nexttrack", "prevtrack",
    *[chr(code) for code in range(ord("a"), ord("z") + 1)],
    *[str(code) for code in range(10)],
}


def press_key(key: str) -> dict:
    normalized = key.strip().lower()
    if normalized not in ALLOWED_KEYS:
        raise ValueError("That key is not in the allowed keyboard set.")
    _pyautogui().press(normalized)
    return {"key": normalized}


def hotkey(keys: list[str]) -> dict:
    normalized = [key.strip().lower() for key in keys]
    if not 1 <= len(normalized) <= 8 or any(key not in ALLOWED_KEYS for key in normalized):
        raise ValueError("Shortcut contains an unsupported key.")
    _pyautogui().hotkey(*normalized)
    return {"keys": normalized}


def type_text(text: str) -> dict:
    if not text or len(text) > 2000 or any(ord(char) < 32 and char not in "\n\t" for char in text):
        raise ValueError("Text must contain 1 to 2,000 printable characters.")
    if os.name == "nt":
        _send_unicode_windows(text)
    else:
        if not text.isascii():
            raise RuntimeError("Unicode typing is available only on Windows.")
        _pyautogui().write(text, interval=0.001)
    return {"characters": len(text)}


def _pyautogui():
    try:
        import pyautogui
    except Exception as exc:
        raise RuntimeError("Keyboard automation is unavailable in this desktop session.") from exc
    pyautogui.FAILSAFE = True
    return pyautogui


def _send_unicode_windows(text: str) -> None:
    import ctypes

    ULONG_PTR = c_size_t

    class KEYBDINPUT(Structure):
        _fields_ = [("wVk", c_ushort), ("wScan", c_ushort), ("dwFlags", c_ulong), ("time", c_ulong), ("dwExtraInfo", ULONG_PTR)]

    class INPUTUNION(Union):
        _fields_ = [("ki", KEYBDINPUT)]

    class INPUT(Structure):
        _anonymous_ = ("union",)
        _fields_ = [("type", c_ulong), ("union", INPUTUNION)]

    inputs: list[INPUT] = []
    for char in text:
        encoded = char.encode("utf-16-le")
        for index in range(0, len(encoded), 2):
            code_unit = int.from_bytes(encoded[index:index + 2], "little")
            inputs.append(INPUT(type=1, ki=KEYBDINPUT(0, code_unit, 0x0004, 0, 0)))
            inputs.append(INPUT(type=1, ki=KEYBDINPUT(0, code_unit, 0x0004 | 0x0002, 0, 0)))
    array_type = INPUT * len(inputs)
    array = array_type(*inputs)
    sent = ctypes.windll.user32.SendInput(len(inputs), array, sizeof(INPUT))
    if sent != len(inputs):
        raise RuntimeError("Windows did not accept all keyboard input events.")
