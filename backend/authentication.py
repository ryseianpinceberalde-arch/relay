from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.database import get_db
from backend.models.device import AuditEvent, AuthSession, Device

COOKIE_NAME = "br_session"


@dataclass
class AuthContext:
    session: AuthSession
    device: Device


class RateLimiter:
    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, period: int) -> None:
        now = time.time()
        with self._lock:
            events = self._events[key]
            while events and events[0] < now - period:
                events.popleft()
            if len(events) >= limit:
                raise HTTPException(status_code=429, detail="Too many requests. Wait a moment and try again.")
            events.append(now)


rate_limiter = RateLimiter()


def digest(value: str) -> str:
    secret = get_settings().secret_key.encode("utf-8")
    return hmac.new(secret, value.encode("utf-8"), hashlib.sha256).hexdigest()


def record_audit(db: Session, action: str, device_id: str | None, detail: str, succeeded: bool = True) -> None:
    db.add(AuditEvent(created_at=time.time(), device_id=device_id, action=action[:64], detail=detail[:500], succeeded=succeeded))


def set_session_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=settings.session_ttl_minutes * 60,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/",
    )


def create_device_session(db: Session, device_id: str | None, device_name: str, kind: str) -> tuple[Device, str, str]:
    now = time.time()
    try:
        parsed_id = str(uuid.UUID(device_id)) if device_id else str(uuid.uuid4())
    except (ValueError, TypeError, AttributeError):
        parsed_id = str(uuid.uuid4())
    clean_name = " ".join(device_name.split())[:80] or "Browser device"
    clean_kind = kind if kind in {"phone", "desktop", "browser"} else "browser"
    device = db.get(Device, parsed_id)
    if device is None:
        device = Device(id=parsed_id, name=clean_name, kind=clean_kind, paired_at=now, last_seen=now, revoked=False)
        db.add(device)
    else:
        if device.revoked:
            raise HTTPException(status_code=403, detail="This device has been revoked. Pair it again from an authorized session.")
        device.name = clean_name
        device.kind = clean_kind
        device.last_seen = now
    token = secrets.token_urlsafe(40)
    csrf_token = secrets.token_urlsafe(32)
    session = AuthSession(
        id=str(uuid.uuid4()),
        token_hash=digest(token),
        csrf_token=csrf_token,
        device_id=parsed_id,
        created_at=now,
        expires_at=now + get_settings().session_ttl_minutes * 60,
    )
    db.add(session)
    db.commit()
    return device, token, csrf_token


def resolve_context(db: Session, token: str | None) -> AuthContext | None:
    if not token:
        return None
    session = db.scalar(select(AuthSession).where(AuthSession.token_hash == digest(token)))
    now = time.time()
    if session is None or session.expires_at <= now:
        if session is not None:
            db.delete(session)
            db.commit()
        return None
    device = db.get(Device, session.device_id)
    if device is None or device.revoked:
        return None
    session.expires_at = now + get_settings().session_ttl_minutes * 60
    device.last_seen = now
    db.commit()
    return AuthContext(session=session, device=device)


def get_auth(request: Request, db: Session = Depends(get_db)) -> AuthContext:
    context = resolve_context(db, request.cookies.get(COOKIE_NAME))
    if context is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sign in to continue.")
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        supplied = request.headers.get("x-csrf-token", "")
        if not hmac.compare_digest(supplied, context.session.csrf_token):
            raise HTTPException(status_code=403, detail="Request verification failed. Refresh the page and try again.")
    return context


def get_optional_auth(request: Request, db: Session = Depends(get_db)) -> AuthContext | None:
    return resolve_context(db, request.cookies.get(COOKIE_NAME))


def client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"
