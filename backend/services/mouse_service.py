from __future__ import annotations

from typing import Literal


def _automation():
    try:
        import pyautogui
    except Exception as exc:  # Import can fail on headless or unsupported desktop sessions.
        raise RuntimeError("Windows desktop automation is unavailable in this session.") from exc
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.015
    return pyautogui


def screen_size() -> tuple[int, int]:
    size = _automation().size()
    return int(size.width), int(size.height)


def move(x: int, y: int) -> dict:
    pyautogui = _automation()
    width, height = screen_size()
    if not 0 <= x < width or not 0 <= y < height:
        raise ValueError("Mouse coordinates are outside the active display.")
    pyautogui.moveTo(x, y, duration=0)
    return {"x": x, "y": y}


def move_relative(dx: int, dy: int) -> dict:
    if abs(dx) > 600 or abs(dy) > 600:
        raise ValueError("A single pointer movement is too large.")
    pyautogui = _automation()
    pyautogui.moveRel(dx, dy, duration=0)
    point = pyautogui.position()
    return {"x": int(point.x), "y": int(point.y)}


def click(button: Literal["left", "right", "middle"] = "left", clicks: int = 1) -> dict:
    if button not in {"left", "right", "middle"} or clicks not in {1, 2}:
        raise ValueError("Unsupported mouse click.")
    _automation().click(button=button, clicks=clicks, interval=0.08)
    return {"button": button, "clicks": clicks}


def scroll(amount: int) -> dict:
    if not -20 <= amount <= 20 or amount == 0:
        raise ValueError("Scroll amount must be between -20 and 20 and cannot be zero.")
    _automation().scroll(amount)
    return {"amount": amount}
