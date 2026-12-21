from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.authentication import AuthContext, get_auth, record_audit
from backend.config import get_settings
from backend.database import get_db
from backend.services import adb_service

router = APIRouter(prefix="/api/phone", tags=["Android control"])


class TapRequest(BaseModel):
    serial: str = Field(min_length=1, max_length=128)
    x: int = Field(ge=0, le=20000)
    y: int = Field(ge=0, le=20000)


class SwipeRequest(BaseModel):
    serial: str = Field(min_length=1, max_length=128)
    x1: int = Field(ge=0, le=20000)
    y1: int = Field(ge=0, le=20000)
    x2: int = Field(ge=0, le=20000)
    y2: int = Field(ge=0, le=20000)
    duration_ms: int = Field(default=350, ge=50, le=5000)


class PhoneText(BaseModel):
    serial: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=500)


class PhoneAction(BaseModel):
    serial: str = Field(min_length=1, max_length=128)
    action: str = Field(pattern=r"^(back|home|recents)$")


class PhoneSerial(BaseModel):
    serial: str = Field(min_length=1, max_length=128)


class OpenApp(BaseModel):
    serial: str = Field(min_length=1, max_length=128)
    package: str = Field(min_length=3, max_length=150)


def _execute(action: str, context: AuthContext, db: Session, operation):
    try:
        result = operation()
    except FileExistsError as exc:
        record_audit(db, action, context.device.id, str(exc), False)
        db.commit()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        record_audit(db, action, context.device.id, str(exc), False)
        db.commit()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (RuntimeError, OSError) as exc:
        record_audit(db, action, context.device.id, str(exc), False)
        db.commit()
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    record_audit(db, action, context.device.id, str(result))
    db.commit()
    return result


@router.get("/status")
def phone_status(context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    return _execute("phone.status", context, db, adb_service.status)


@router.get("/info/{serial}")
def phone_info(serial: str, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    return _execute("phone.info", context, db, lambda: adb_service.device_info(serial))


@router.post("/tap")
def tap(payload: TapRequest, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    return _execute("phone.tap", context, db, lambda: adb_service.tap(payload.serial, payload.x, payload.y))


@router.post("/swipe")
def swipe(payload: SwipeRequest, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    return _execute("phone.swipe", context, db, lambda: adb_service.swipe(payload.serial, payload.x1, payload.y1, payload.x2, payload.y2, payload.duration_ms))


@router.post("/type")
def type_text(payload: PhoneText, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    return _execute("phone.type", context, db, lambda: adb_service.type_text(payload.serial, payload.text))


@router.post("/navigation")
def navigation(payload: PhoneAction, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    return _execute("phone.navigation", context, db, lambda: adb_service.navigation(payload.serial, payload.action))


@router.post("/open-app")
def open_app(payload: OpenApp, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    return _execute("phone.open_app", context, db, lambda: adb_service.open_app(payload.serial, payload.package))


@router.post("/mirror")
def mirror(payload: PhoneSerial, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    return _execute("phone.mirror", context, db, lambda: adb_service.start_scrcpy(payload.serial))


def _file_name(name: str | None) -> str:
    clean = (name or "").replace("\\", "/").split("/")[-1]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}", clean) or clean in {".", ".."}:
        raise HTTPException(status_code=400, detail="Unsupported filename.")
    return clean


async def _save_upload(file: UploadFile) -> tuple[Path, str, int]:
    filename = _file_name(file.filename)
    limit = get_settings().max_upload_mb * 1024 * 1024
    fd, temp_name = tempfile.mkstemp(prefix="remote-phone-", suffix=".upload", dir=str(Path.cwd() / "state"))
    size = 0
    try:
        with os.fdopen(fd, "wb") as target:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(status_code=413, detail=f"Upload exceeds {get_settings().max_upload_mb} MB.")
                target.write(chunk)
    except Exception:
        Path(temp_name).unlink(missing_ok=True)
        raise
    finally:
        await file.close()
    return Path(temp_name), filename, size


@router.post("/files/push")
async def push_file(serial: str = Form(..., min_length=1, max_length=128), file: UploadFile = File(...), context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    temp_path, filename, size = await _save_upload(file)
    try:
        result = _execute("phone.file_push", context, db, lambda: adb_service.push_file(serial, temp_path, filename))
        return {**result, "size": size}
    finally:
        temp_path.unlink(missing_ok=True)


@router.post("/files/pull")
def pull_file(serial: str = Form(..., min_length=1, max_length=128), filename: str = Form(..., max_length=120), root_id: str = Form(..., max_length=32), context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    roots = dict(get_settings().configured_roots())
    root = roots.get(root_id)
    if root is None:
        raise HTTPException(status_code=400, detail="Unknown file root.")
    clean_name = _file_name(filename)
    destination = root / clean_name
    return _execute("phone.file_pull", context, db, lambda: adb_service.pull_file(serial, clean_name, destination))
