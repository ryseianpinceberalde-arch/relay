from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from backend.authentication import AuthContext, get_auth, record_audit
from backend.database import get_db
from backend.services import keyboard_service, mouse_service, pc_service, screenshot_service
from sqlalchemy.orm import Session

router = APIRouter(prefix="/api/pc", tags=["PC control"])


class MoveRequest(BaseModel):
    x: int = Field(ge=0, le=20000)
    y: int = Field(ge=0, le=20000)


class ClickRequest(BaseModel):
    button: str = Field(default="left", pattern=r"^(left|right|middle)$")
    clicks: int = Field(default=1, ge=1, le=2)


class ScrollRequest(BaseModel):
    amount: int = Field(ge=-20, le=20)


class KeyRequest(BaseModel):
    key: str = Field(min_length=1, max_length=20)


class HotkeyRequest(BaseModel):
    keys: list[str] = Field(min_length=1, max_length=8)


class TextRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


def _run(action: str, fn, context: AuthContext, db: Session):
    try:
        result = fn()
        record_audit(db, action, context.device.id, str(result))
        db.commit()
        return result
    except (ValueError, RuntimeError) as exc:
        record_audit(db, action, context.device.id, str(exc), False)
        db.commit()
        raise HTTPException(status_code=400 if isinstance(exc, ValueError) else 503, detail=str(exc)) from exc


@router.get("/info")
def get_info(context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    return _run("pc.info", pc_service.system_info, context, db)


@router.post("/mouse/move")
def move_mouse(payload: MoveRequest, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    return _run("pc.mouse.move", lambda: mouse_service.move(payload.x, payload.y), context, db)


@router.post("/mouse/click")
def click_mouse(payload: ClickRequest, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    return _run("pc.mouse.click", lambda: mouse_service.click(payload.button, payload.clicks), context, db)


@router.post("/mouse/scroll")
def scroll_mouse(payload: ScrollRequest, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    if payload.amount == 0:
        raise HTTPException(status_code=422, detail="Scroll amount cannot be zero.")
    return _run("pc.mouse.scroll", lambda: mouse_service.scroll(payload.amount), context, db)


@router.post("/keyboard/press")
def press_key(payload: KeyRequest, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    return _run("pc.keyboard.press", lambda: keyboard_service.press_key(payload.key), context, db)


@router.post("/keyboard/hotkey")
def hotkey(payload: HotkeyRequest, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    return _run("pc.keyboard.hotkey", lambda: keyboard_service.hotkey(payload.keys), context, db)


@router.post("/keyboard/type")
def type_text(payload: TextRequest, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    return _run("pc.keyboard.type", lambda: keyboard_service.type_text(payload.text), context, db)


@router.get("/screenshot")
def screenshot(context: AuthContext = Depends(get_auth)):
    try:
        body = screenshot_service.screenshot_jpeg()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return Response(content=body, media_type="image/jpeg", headers={"Cache-Control": "no-store"})
