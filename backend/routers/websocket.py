from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, ValidationError

from backend.authentication import COOKIE_NAME, rate_limiter, record_audit, resolve_context
from backend.database import SessionLocal
from backend.services import keyboard_service, mouse_service
from backend.websocket_manager import manager

router = APIRouter()


class WsMessage(BaseModel):
    id: str = Field(min_length=1, max_length=80)
    type: str = Field(min_length=1, max_length=40)
    data: dict[str, Any] = Field(default_factory=dict)


def _dispatch(message: WsMessage) -> dict:
    data = message.data
    if message.type == "ping":
        return {"pong": True}
    if message.type == "pc.mouse.move_relative":
        dx, dy = data.get("dx"), data.get("dy")
        if type(dx) is not int or type(dy) is not int:
            raise ValueError("dx and dy must be whole numbers.")
        return mouse_service.move_relative(dx, dy)
    if message.type == "pc.mouse.click":
        button, clicks = data.get("button", "left"), data.get("clicks", 1)
        if button not in {"left", "right", "middle"} or type(clicks) is not int:
            raise ValueError("Unsupported click arguments.")
        return mouse_service.click(button, clicks)
    if message.type == "pc.mouse.scroll":
        amount = data.get("amount")
        if type(amount) is not int:
            raise ValueError("Scroll amount must be a whole number.")
        return mouse_service.scroll(amount)
    if message.type == "pc.keyboard.press":
        key = data.get("key")
        if not isinstance(key, str):
            raise ValueError("Key must be a string.")
        return keyboard_service.press_key(key)
    if message.type == "pc.keyboard.type":
        value = data.get("text")
        if not isinstance(value, str):
            raise ValueError("Text must be a string.")
        return keyboard_service.type_text(value)
    if message.type == "pc.keyboard.hotkey":
        keys = data.get("keys")
        if not isinstance(keys, list) or any(not isinstance(key, str) for key in keys):
            raise ValueError("Keys must be a list of strings.")
        return keyboard_service.hotkey(keys)
    raise ValueError("Unsupported WebSocket command.")


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    origin = websocket.headers.get("origin")
    host = websocket.headers.get("host", "")
    if origin:
        from urllib.parse import urlparse

        parsed = urlparse(origin)
        if parsed.netloc.casefold() != host.casefold() or parsed.scheme not in {"http", "https"}:
            await websocket.close(code=4403, reason="Origin rejected")
            return
    else:
        await websocket.close(code=4403, reason="Origin required")
        return

    session_cookie = websocket.cookies.get(COOKIE_NAME)
    with SessionLocal() as db:
        context = resolve_context(db, session_cookie)
        if context is None:
            await websocket.close(code=4401, reason="Authentication required")
            return
        device_id, device_name = context.device.id, context.device.name

    await manager.connect(websocket)
    await manager.broadcast({"type": "device.status", "device_id": device_id, "name": device_name, "connected": True, "connections": manager.connection_count})
    try:
        while True:
            raw = await websocket.receive_text()
            if len(raw) > 8192:
                await websocket.close(code=1009, reason="Message too large")
                break
            message_id = "invalid"
            message_type = "ws.invalid"
            try:
                rate_limiter.check(f"ws:{device_id}", 1200, 60)
                with SessionLocal() as db:
                    context = resolve_context(db, session_cookie)
                    if context is None:
                        await websocket.close(code=4401, reason="Session expired or revoked")
                        break
                message = WsMessage.model_validate_json(raw)
                message_id, message_type = message.id, message.type
                result = _dispatch(message)
                with SessionLocal() as db:
                    record_audit(db, message.type, device_id, json.dumps(result, ensure_ascii=False))
                    db.commit()
                await websocket.send_json({"type": "ack", "id": message.id, "ok": True, "result": result})
            except (ValidationError, ValueError, RuntimeError) as exc:
                with SessionLocal() as db:
                    record_audit(db, message_type, device_id, str(exc), False)
                    db.commit()
                await websocket.send_json({"type": "ack", "id": message_id, "ok": False, "error": str(exc)[:300]})
            except Exception as exc:
                with SessionLocal() as db:
                    record_audit(db, message_type, device_id, str(exc), False)
                    db.commit()
                await websocket.send_json({"type": "ack", "id": message_id, "ok": False, "error": f"Device command failed: {str(exc)[:250]}"})
    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect(websocket)
        await manager.broadcast({"type": "device.status", "device_id": device_id, "name": device_name, "connected": False, "connections": manager.connection_count})
