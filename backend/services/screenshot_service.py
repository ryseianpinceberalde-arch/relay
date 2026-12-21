from __future__ import annotations

from io import BytesIO


def screenshot_jpeg() -> bytes:
    try:
        import pyautogui
        from PIL import Image
    except Exception as exc:
        raise RuntimeError("Screen capture is unavailable in this desktop session.") from exc
    try:
        image: Image.Image = pyautogui.screenshot()
        image.thumbnail((1920, 1200))
        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=72, optimize=True)
        return buffer.getvalue()
    except Exception as exc:
        raise RuntimeError("Could not capture the Windows desktop. Check that a user is signed in locally.") from exc
