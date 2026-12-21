from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.authentication import AuthContext, get_auth, record_audit
from backend.database import get_db
from backend.models.device import AuditEvent, AuthSession, Device

router = APIRouter(prefix="/api/devices", tags=["devices"])


@router.get("")
def list_devices(_: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    devices = db.scalars(select(Device).order_by(Device.paired_at.desc())).all()
    now = time.time()
    return {
        "devices": [
            {
                "id": device.id,
                "name": device.name,
                "kind": device.kind,
                "paired_at": device.paired_at,
                "last_seen": device.last_seen,
                "online": not device.revoked and now - device.last_seen < 90,
                "revoked": device.revoked,
            }
            for device in devices
        ]
    }


@router.post("/{device_id}/revoke")
def revoke_device(device_id: str, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found.")
    if device.id == context.device.id:
        raise HTTPException(status_code=400, detail="Sign out on this device to revoke its session.")
    device.revoked = True
    db.query(AuthSession).filter(AuthSession.device_id == device.id).delete(synchronize_session=False)
    record_audit(db, "device.revoke", context.device.id, f"Revoked device {device.name}")
    db.commit()
    return {"ok": True}


@router.get("/audit")
def audit_events(_: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    events = db.scalars(select(AuditEvent).order_by(AuditEvent.created_at.desc()).limit(100)).all()
    return {
        "events": [
            {"at": event.created_at, "device_id": event.device_id, "action": event.action, "detail": event.detail, "succeeded": event.succeeded}
            for event in events
        ]
    }
