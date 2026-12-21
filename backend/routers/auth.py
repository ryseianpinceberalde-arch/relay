from __future__ import annotations

import secrets
import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from backend.authentication import (
    COOKIE_NAME,
    AuthContext,
    client_key,
    create_device_session,
    digest,
    get_auth,
    rate_limiter,
    record_audit,
    set_session_cookie,
)
from backend.config import get_settings
from backend.database import get_db
from backend.models.device import AuditEvent, AuthSession, Device, PairCode

router = APIRouter(prefix="/api/auth", tags=["authentication"])


class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=256)
    device_id: str | None = Field(default=None, max_length=64)
    device_name: str = Field(default="Browser device", max_length=120)
    kind: str = Field(default="browser", max_length=20)


class PairRequest(BaseModel):
    code: str = Field(pattern=r"^\d{6}$")
    device_id: str | None = Field(default=None, max_length=64)
    device_name: str = Field(default="Paired device", max_length=120)
    kind: str = Field(default="phone", max_length=20)


@router.post("/login")
def login(payload: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    rate_limiter.check(f"login:{client_key(request)}", 8, 300)
    if not secrets.compare_digest(payload.password, get_settings().admin_password):
        record_audit(db, "auth.login", None, "Rejected password", False)
        db.commit()
        raise HTTPException(status_code=401, detail="The password was not accepted.")
    device, token, csrf = create_device_session(db, payload.device_id, payload.device_name, payload.kind)
    set_session_cookie(response, token)
    record_audit(db, "auth.login", device.id, "Password login")
    db.commit()
    return {"ok": True, "csrf_token": csrf, "device": {"id": device.id, "name": device.name, "kind": device.kind}}


@router.post("/pair-code")
def create_pair_code(context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    now = time.time()
    db.query(PairCode).filter(PairCode.expires_at < now - 86400).delete(synchronize_session=False)
    code = f"{secrets.randbelow(1_000_000):06d}"
    db.add(PairCode(code_hash=digest(code), created_at=now, expires_at=now + 300, used_at=None))
    record_audit(db, "device.pair_code", context.device.id, "Created a five-minute one-use code")
    db.commit()
    return {"code": code, "expires_in": 300}


@router.post("/pair")
def pair(payload: PairRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    rate_limiter.check(f"pair:{client_key(request)}", 8, 300)
    now = time.time()
    consumed = db.execute(
        update(PairCode)
        .where(PairCode.code_hash == digest(payload.code), PairCode.used_at.is_(None), PairCode.expires_at >= now)
        .values(used_at=now)
    )
    if consumed.rowcount != 1:
        record_audit(db, "device.pair", None, "Rejected pairing code", False)
        db.commit()
        raise HTTPException(status_code=401, detail="The pairing code is invalid or expired.")
    device, token, csrf = create_device_session(db, payload.device_id, payload.device_name, payload.kind)
    set_session_cookie(response, token)
    record_audit(db, "device.pair", device.id, "Paired using one-time code")
    db.commit()
    return {"ok": True, "csrf_token": csrf, "device": {"id": device.id, "name": device.name, "kind": device.kind}}


@router.get("/me")
def me(context: AuthContext = Depends(get_auth)):
    return {
        "authenticated": True,
        "csrf_token": context.session.csrf_token,
        "device": {"id": context.device.id, "name": context.device.name, "kind": context.device.kind},
    }


@router.post("/logout")
def logout(response: Response, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    db.delete(context.session)
    record_audit(db, "auth.logout", context.device.id, "Session ended")
    db.commit()
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, secure=get_settings().cookie_secure, samesite="strict")
    return {"ok": True}
