from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.authentication import AuthContext, get_auth, record_audit
from backend.database import get_db
from backend.services import power_service, wol_service

router = APIRouter(prefix="/api/power", tags=["power management"])


class PowerAction(BaseModel):
    action: str = Field(pattern=r"^(shutdown|restart|sleep|lock|cancel)$")


class WakeRequest(BaseModel):
    mac_address: str = Field(min_length=12, max_length=17)
    broadcast_ip: str = Field(default="255.255.255.255", max_length=45)
    port: int = Field(default=9, ge=1, le=65535)


@router.post("/action")
def action(payload: PowerAction, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    try:
        result = power_service.request_power_action(payload.action)
    except (RuntimeError, ValueError) as exc:
        record_audit(db, f"power.{payload.action}", context.device.id, str(exc), False)
        db.commit()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    detail = f"Scheduled for 30 seconds" if result.get("status") == "scheduled" else str(result.get("status", "executed"))
    record_audit(db, f"power.{payload.action}", context.device.id, detail)
    db.commit()
    return result


@router.post("/wake")
def wake(payload: WakeRequest, context: AuthContext = Depends(get_auth), db: Session = Depends(get_db)):
    try:
        result = wol_service.send_magic_packet(payload.mac_address, payload.broadcast_ip, payload.port)
    except (ValueError, OSError) as exc:
        record_audit(db, "power.wake", context.device.id, str(exc), False)
        db.commit()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    record_audit(db, "power.wake", context.device.id, f"Sent WOL packet to {result['mac']} at {result['broadcast']}")
    db.commit()
    return {"status": "sent", **result}
