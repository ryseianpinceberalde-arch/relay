from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
SESSION_SECRET = os.environ.get("SESSION_SECRET", "")
AGENT_TOKEN = os.environ.get("AGENT_TOKEN", "")
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "true").lower() == "true"
SESSION_TTL_SECONDS = 12 * 60 * 60
MAX_FORWARD_BYTES = 20 * 1024 * 1024
SESSION_COOKIE = "relaydesk_session"
ALLOWED_ORIGINS = {value.strip().rstrip("/") for value in os.environ.get(
    "ALLOWED_WEB_ORIGINS", "http://127.0.0.1:8000,http://localhost:8000,http://testserver"
).split(",") if value.strip()}


@dataclass
class RelaySession:
    sid: str
    device_id: str
    name: str
    kind: str
    expires_at: int
    last_seen: float


class Hub:
    def __init__(self) -> None:
        self.agent: WebSocket | None = None
        self.agent_name = "Windows PC"
        self.agent_connected_at: float | None = None
        self.browsers: dict[str, WebSocket] = {}
        self.browser_sessions: dict[str, str] = {}
        self.sessions: dict[str, RelaySession] = {}
        self.revoked: set[str] = set()
        self.pair_codes: dict[str, float] = {}
        self.pending_http: dict[str, asyncio.Future] = {}
        self.audit: deque[dict] = deque(maxlen=500)
        self.limits: dict[str, deque[float]] = defaultdict(deque)
        self.send_lock = asyncio.Lock()
        self.limit_lock = asyncio.Lock()

    def log(self, action: str, detail: str = "", device_id: str | None = None, succeeded: bool = True) -> None:
        self.audit.appendleft({"at": time.time(), "action": action[:64], "detail": detail[:500], "device_id": device_id, "succeeded": succeeded})

    async def send_agent(self, message: dict) -> None:
        if self.agent is None:
            raise RuntimeError("The Windows agent is offline.")
        async with self.send_lock:
            await self.agent.send_json(message)

    async def rate_check(self, key: str, limit: int, seconds: int) -> None:
        now = time.time()
        async with self.limit_lock:
            events = self.limits[key]
            while events and events[0] <= now - seconds:
                events.popleft()
            if len(events) >= limit:
                raise HTTPException(status_code=429, detail="Too many requests. Wait and try again.")
            events.append(now)


hub = Hub()
app = FastAPI(title="Relaydesk Cloud Relay", docs_url=None, redoc_url=None, openapi_url=None)


@app.on_event("startup")
async def validate_runtime_secrets() -> None:
    if len(ADMIN_PASSWORD) < 12 or len(SESSION_SECRET) < 32 or len(AGENT_TOKEN) < 32:
        raise RuntimeError("ADMIN_PASSWORD, SESSION_SECRET, and AGENT_TOKEN must be set as Cloud Run secrets.")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _signed_token(purpose: str, payload: dict) -> str:
    packed = _b64(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(SESSION_SECRET.encode(), f"{purpose}.{packed}".encode(), hashlib.sha256).hexdigest()
    return f"{packed}.{signature}"


def _verify_token(purpose: str, token: str) -> dict | None:
    try:
        packed, signature = token.split(".", 1)
        expected = hmac.new(SESSION_SECRET.encode(), f"{purpose}.{packed}".encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return None
        value = json.loads(_unb64(packed))
        if not isinstance(value, dict) or int(value.get("exp", 0)) < time.time():
            return None
        return value
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def _new_session(name: str, kind: str, device_id: str | None = None) -> tuple[RelaySession, str, str]:
    now = int(time.time())
    session = RelaySession(
        sid=secrets.token_urlsafe(24),
        device_id=device_id if device_id and len(device_id) <= 64 else str(uuid.uuid4()),
        name=" ".join(name.split())[:80] or "Browser device",
        kind=kind if kind in {"phone", "desktop", "browser"} else "browser",
        expires_at=now + SESSION_TTL_SECONDS,
        last_seen=float(now),
    )
    cookie = _signed_token("session", {"sid": session.sid, "device_id": session.device_id, "name": session.name, "kind": session.kind, "exp": session.expires_at})
    csrf = hmac.new(SESSION_SECRET.encode(), f"csrf:{session.sid}".encode(), hashlib.sha256).hexdigest()
    return session, cookie, csrf


def _session_from_request(request: Request) -> RelaySession | None:
    payload = _verify_token("session", request.cookies.get(SESSION_COOKIE, ""))
    if payload is None or payload.get("sid") in hub.revoked:
        return None
    session = hub.sessions.get(str(payload["sid"]))
    if session is None:
        return None
    if session.expires_at < time.time():
        return None
    session.last_seen = time.time()
    return session


def _require_session(request: Request) -> RelaySession:
    session = _session_from_request(request)
    if session is None:
        raise HTTPException(status_code=401, detail="Sign in to continue.")
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        expected = hmac.new(SESSION_SECRET.encode(), f"csrf:{session.sid}".encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(request.headers.get("x-csrf-token", ""), expected):
            raise HTTPException(status_code=403, detail="Request verification failed. Refresh and try again.")
    return session


def _set_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE, token, max_age=SESSION_TTL_SECONDS, httponly=True,
        secure=COOKIE_SECURE, samesite="strict", path="/",
    )


def _session_payload(session: RelaySession) -> dict:
    return {"sid": session.sid, "exp": int(time.time()) + 60}


def _response_session(session: RelaySession, csrf: str) -> dict:
    ticket = _signed_token("websocket", _session_payload(session))
    return {
        "ok": True,
        "csrf_token": csrf,
        "websocket_ticket": ticket,
        "device": {"id": session.device_id, "name": session.name, "kind": session.kind},
    }


class LoginBody(BaseModel):
    password: str = Field(min_length=1, max_length=256)
    device_id: str | None = Field(default=None, max_length=64)
    device_name: str = Field(default="Browser device", max_length=120)
    kind: str = Field(default="browser", max_length=20)


class PairBody(BaseModel):
    code: str = Field(pattern=r"^\d{6}$")
    device_id: str | None = Field(default=None, max_length=64)
    device_name: str = Field(default="Paired device", max_length=120)
    kind: str = Field(default="phone", max_length=20)


@app.get("/healthz")
async def health() -> dict:
    return {"ok": True, "agent_connected": hub.agent is not None}


@app.post("/api/auth/login")
async def login(payload: LoginBody, request: Request, response: Response) -> dict:
    await hub.rate_check(f"login:{request.client.host if request.client else 'unknown'}", 8, 300)
    if not hmac.compare_digest(payload.password, ADMIN_PASSWORD):
        hub.log("auth.login", "Rejected password", succeeded=False)
        raise HTTPException(status_code=401, detail="The password was not accepted.")
    session, cookie, csrf = _new_session(payload.device_name, payload.kind, payload.device_id)
    hub.sessions[session.sid] = session
    _set_cookie(response, cookie)
    hub.log("auth.login", "Remote browser signed in", session.device_id)
    return _response_session(session, csrf)


@app.post("/api/auth/pair")
async def pair(payload: PairBody, request: Request, response: Response) -> dict:
    await hub.rate_check(f"pair:{request.client.host if request.client else 'unknown'}", 8, 300)
    expires = hub.pair_codes.pop(payload.code, None)
    if expires is None or expires < time.time():
        hub.log("device.pair", "Rejected pairing code", succeeded=False)
        raise HTTPException(status_code=401, detail="The pairing code is invalid or expired.")
    session, cookie, csrf = _new_session(payload.device_name, payload.kind, payload.device_id)
    hub.sessions[session.sid] = session
    _set_cookie(response, cookie)
    hub.log("device.pair", "Paired using one-use code", session.device_id)
    return _response_session(session, csrf)


@app.get("/api/auth/me")
async def me(request: Request) -> dict:
    session = _require_session(request)
    csrf = hmac.new(SESSION_SECRET.encode(), f"csrf:{session.sid}".encode(), hashlib.sha256).hexdigest()
    result = _response_session(session, csrf)
    result["authenticated"] = True
    return result


@app.post("/api/auth/logout")
async def logout(request: Request, response: Response) -> dict:
    session = _require_session(request)
    hub.revoked.add(session.sid)
    hub.sessions.pop(session.sid, None)
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, secure=COOKIE_SECURE, samesite="strict")
    hub.log("auth.logout", "Remote session ended", session.device_id)
    return {"ok": True}


@app.post("/api/auth/pair-code")
async def create_pair_code(request: Request) -> dict:
    session = _require_session(request)
    now = time.time()
    hub.pair_codes = {code: expiry for code, expiry in hub.pair_codes.items() if expiry > now}
    for _ in range(5):
        code = f"{secrets.randbelow(1_000_000):06d}"
        if code not in hub.pair_codes:
            hub.pair_codes[code] = now + 300
            break
    else:
        raise HTTPException(status_code=503, detail="Could not issue a pairing code.")
    hub.log("device.pair_code", "Created a five-minute one-use code", session.device_id)
    return {"code": code, "expires_in": 300}


@app.get("/api/devices")
async def list_devices(request: Request) -> dict:
    _require_session(request)
    now = time.time()
    sessions = [value for value in hub.sessions.values() if value.expires_at > now and value.sid not in hub.revoked]
    devices = [{
        "id": item.device_id, "name": item.name, "kind": item.kind, "paired_at": item.last_seen,
        "last_seen": item.last_seen, "online": item.sid in hub.browser_sessions.values(), "revoked": False,
    } for item in sessions]
    devices.append({
        "id": "windows-agent", "name": hub.agent_name, "kind": "desktop", "paired_at": hub.agent_connected_at or 0,
        "last_seen": hub.agent_connected_at or 0, "online": hub.agent is not None, "revoked": False,
    })
    return {"devices": devices}


@app.post("/api/devices/{device_id}/revoke")
async def revoke_device(device_id: str, request: Request) -> dict:
    session = _require_session(request)
    if session.device_id == device_id:
        raise HTTPException(status_code=400, detail="Sign out on this device to revoke its session.")
    matches = [item for item in hub.sessions.values() if item.device_id == device_id]
    if not matches:
        raise HTTPException(status_code=404, detail="Device not found.")
    for item in matches:
        hub.revoked.add(item.sid)
        hub.sessions.pop(item.sid, None)
        for browser_id, socket in list(hub.browsers.items()):
            if hub.browser_sessions.get(browser_id) == item.sid:
                try:
                    await socket.close(code=4401, reason="Device revoked")
                except Exception:
                    pass
    hub.log("device.revoke", f"Revoked device {device_id}", session.device_id)
    return {"ok": True}


@app.get("/api/devices/audit")
async def audit_events(request: Request) -> dict:
    _require_session(request)
    return {"events": list(hub.audit)[:100]}


@app.api_route("/api/{api_path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
async def forward_to_windows(api_path: str, request: Request) -> Response:
    session = _require_session(request)
    if request.method == "OPTIONS":
        return Response(status_code=204)
    body = await request.body()
    if len(body) > MAX_FORWARD_BYTES:
        raise HTTPException(status_code=413, detail=f"Remote transfer request exceeds {MAX_FORWARD_BYTES // (1024 * 1024)} MB.")
    if ".." in api_path.split("/") or api_path.startswith("/"):
        raise HTTPException(status_code=400, detail="Invalid API path.")
    if hub.agent is None:
        raise HTTPException(status_code=503, detail="The Windows agent is offline. Start it on the PC.")
    request_id = str(uuid.uuid4())
    future = asyncio.get_running_loop().create_future()
    hub.pending_http[request_id] = future
    target = request.url.path
    if request.url.query:
        target += "?" + request.url.query
    message = {
        "type": "http.forward", "id": request_id, "method": request.method,
        "path": target, "content_type": request.headers.get("content-type", ""),
        "body": base64.b64encode(body).decode("ascii"),
    }
    try:
        await hub.send_agent(message)
        result = await asyncio.wait_for(future, timeout=48)
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=504, detail="Windows agent did not finish the request in time.") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    finally:
        hub.pending_http.pop(request_id, None)
    try:
        response_body = base64.b64decode(result.get("body", ""), validate=True)
    except (ValueError, TypeError):
        raise HTTPException(status_code=502, detail="Windows agent returned an invalid response.")
    response_headers = {}
    for name in ("content-type", "content-disposition", "cache-control"):
        value = result.get(name.replace("-", "_"))
        if value:
            response_headers[name] = value
    hub.log(f"remote.{request.method.lower()}", f"/api/{api_path}", session.device_id, int(result.get("status", 500)) < 400)
    return Response(content=response_body, status_code=int(result.get("status", 502)), headers=response_headers)


@app.websocket("/ws/agent")
async def agent_socket(websocket: WebSocket) -> None:
    await websocket.accept()
    try:
        auth = await asyncio.wait_for(websocket.receive_json(), timeout=10)
    except Exception:
        await websocket.close(code=4401, reason="Agent authentication required")
        return
    supplied = str(auth.get("token", "")) if isinstance(auth, dict) else ""
    if not isinstance(auth, dict) or auth.get("type") != "agent.auth" or not hmac.compare_digest(supplied, AGENT_TOKEN):
        await websocket.close(code=4401, reason="Agent token rejected")
        return
    old_agent = hub.agent
    hub.agent = websocket
    hub.agent_name = str(auth.get("name", "Windows PC"))[:80]
    hub.agent_connected_at = time.time()
    if old_agent is not None and old_agent is not websocket:
        try:
            await old_agent.close(code=4001, reason="Replaced by a new agent connection")
        except Exception:
            pass
    hub.log("agent.connect", f"{hub.agent_name} connected")
    await websocket.send_json({"type": "agent.ready"})
    await _broadcast_device_status(True)
    try:
        while True:
            message = await websocket.receive_json()
            if not isinstance(message, dict):
                continue
            if message.get("type") == "http.response":
                future = hub.pending_http.get(str(message.get("id", "")))
                if future is not None and not future.done():
                    future.set_result(message)
            elif message.get("type") == "browser.event":
                browser = hub.browsers.get(str(message.get("browser_id", "")))
                if browser is not None:
                    await browser.send_json(message.get("message", {}))
            elif message.get("type") == "browser.ready":
                browser = hub.browsers.get(str(message.get("browser_id", "")))
                if browser is not None:
                    await browser.send_json({"type": "device.status", "device_id": "windows-agent", "name": hub.agent_name, "connected": True})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        if hub.agent is websocket:
            hub.agent = None
            for future in list(hub.pending_http.values()):
                if not future.done():
                    future.set_exception(RuntimeError("The Windows agent disconnected."))
            hub.pending_http.clear()
            await _broadcast_device_status(False)


@app.websocket("/ws/browser")
async def browser_socket(websocket: WebSocket) -> None:
    origin = websocket.headers.get("origin", "").rstrip("/")
    if origin not in ALLOWED_ORIGINS:
        await websocket.close(code=4403, reason="Origin rejected")
        return
    await websocket.accept()
    try:
        auth = await asyncio.wait_for(websocket.receive_json(), timeout=10)
    except Exception:
        await websocket.close(code=4401, reason="WebSocket ticket required")
        return
    ticket = _verify_token("websocket", str(auth.get("ticket", ""))) if isinstance(auth, dict) and auth.get("type") == "auth" else None
    sid = str(ticket.get("sid", "")) if ticket else ""
    session = hub.sessions.get(sid)
    if ticket is None or sid in hub.revoked or session is None or session.expires_at <= time.time():
        await websocket.close(code=4401, reason="WebSocket ticket expired or invalid")
        return
    browser_id = str(uuid.uuid4())
    hub.browsers[browser_id] = websocket
    hub.browser_sessions[browser_id] = sid
    await websocket.send_json({"type": "auth.ok"})
    await websocket.send_json({"type": "device.status", "device_id": "windows-agent", "name": hub.agent_name, "connected": hub.agent is not None})
    if hub.agent is not None:
        try:
            await hub.send_agent({"type": "browser.connect", "browser_id": browser_id})
        except Exception:
            await websocket.send_json({"type": "device.status", "device_id": "windows-agent", "name": hub.agent_name, "connected": False})
    hub.log("browser.ws_connect", "Dashboard live channel connected", session.device_id)
    try:
        while True:
            raw = await websocket.receive_text()
            if len(raw) > 8192:
                await websocket.close(code=1009, reason="Message too large")
                break
            await hub.rate_check(f"ws:{sid}", 1200, 60)
            try:
                message = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "ack", "id": "invalid", "ok": False, "error": "Invalid JSON message."})
                continue
            if not isinstance(message, dict) or not isinstance(message.get("id"), str) or not isinstance(message.get("type"), str):
                await websocket.send_json({"type": "ack", "id": "invalid", "ok": False, "error": "Message requires an id and type."})
                continue
            if message["type"] not in {"ping", "pc.mouse.move_relative", "pc.mouse.click", "pc.mouse.scroll", "pc.keyboard.press", "pc.keyboard.type", "pc.keyboard.hotkey"}:
                await websocket.send_json({"type": "ack", "id": message["id"], "ok": False, "error": "Unsupported command."})
                continue
            if hub.agent is None:
                await websocket.send_json({"type": "ack", "id": message["id"], "ok": False, "error": "The Windows agent is offline."})
                continue
            try:
                await hub.send_agent({"type": "browser.command", "browser_id": browser_id, "message": message})
            except Exception as exc:
                await websocket.send_json({"type": "ack", "id": message["id"], "ok": False, "error": str(exc)[:200]})
    except WebSocketDisconnect:
        pass
    except HTTPException as exc:
        try:
            await websocket.send_json({"type": "ack", "id": "rate-limit", "ok": False, "error": str(exc.detail)})
        except Exception:
            pass
    finally:
        hub.browsers.pop(browser_id, None)
        hub.browser_sessions.pop(browser_id, None)
        if hub.agent is not None:
            try:
                await hub.send_agent({"type": "browser.close", "browser_id": browser_id})
            except Exception:
                pass
        hub.log("browser.ws_disconnect", "Dashboard live channel disconnected", session.device_id)


async def _broadcast_device_status(connected: bool) -> None:
    event = {"type": "device.status", "device_id": "windows-agent", "name": hub.agent_name, "connected": connected}
    for browser in list(hub.browsers.values()):
        try:
            await browser.send_json(event)
        except Exception:
            pass
