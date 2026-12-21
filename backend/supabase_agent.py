from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
from websockets.asyncio.client import connect

from backend.config import get_settings

LOCAL_HTTP = "http://127.0.0.1:8000"
LOCAL_WS = "ws://127.0.0.1:8000/ws"
MAX_BODY_BYTES = 6 * 1024 * 1024
ALLOWED_WS_COMMANDS = {
    "ping", "pc.mouse.move_relative", "pc.mouse.click", "pc.mouse.scroll",
    "pc.keyboard.press", "pc.keyboard.type", "pc.keyboard.hotkey",
}
UID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
LOG = logging.getLogger("relaydesk.supabase-agent")


@dataclass
class BrowserContext:
    client: httpx.AsyncClient
    csrf_token: str
    device: dict[str, str]
    lock: asyncio.Lock


class SupabaseRelayAgent:
    """Windows-side bridge using Supabase Data API and the local FastAPI app."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.supabase_url = self.settings.supabase_url.rstrip("/")
        self.publishable_key = self.settings.supabase_publishable_key
        self.secret_key = self.settings.supabase_secret_key
        self.db = httpx.AsyncClient(timeout=httpx.Timeout(connect=20, read=20, write=30, pool=30))
        self.sessions: dict[str, dict[str, Any]] = {}
        self.contexts: dict[str, BrowserContext] = {}
        self.user_locks: dict[str, asyncio.Lock] = {}
        self.inflight: set[str] = set()
        self.tasks: set[asyncio.Task] = set()
        self.stopping = asyncio.Event()
        self.last_cleanup = 0.0

    def _validate_config(self) -> None:
        if not self.supabase_url.startswith("https://"):
            raise RuntimeError("SUPABASE_URL must be an HTTPS Supabase project URL in .env.")
        if not self.secret_key:
            raise RuntimeError("SUPABASE_SECRET_KEY is missing from .env.")
        if not self.settings.admin_password:
            raise RuntimeError("ADMIN_PASSWORD is missing from the Windows .env file.")

    def _admin_headers(self, *, prefer: str | None = None) -> dict[str, str]:
        headers = {"apikey": self.secret_key, "Accept": "application/json"}
        # Legacy service_role keys are JWTs and are used in both headers. New sb_secret keys
        # must only be sent in apikey because they are not JWTs.
        if self.secret_key.startswith("eyJ"):
            headers["Authorization"] = f"Bearer {self.secret_key}"
        if prefer:
            headers["Prefer"] = prefer
        return headers

    def _table_url(self, table: str) -> str:
        return f"{self.supabase_url}/rest/v1/{table}"

    async def _admin_request(
        self,
        method: str,
        table: str,
        *,
        params: dict[str, str] | None = None,
        body: Any = None,
        prefer: str | None = None,
    ) -> httpx.Response:
        response = await self.db.request(
            method,
            self._table_url(table),
            params=params,
            json=body,
            headers=self._admin_headers(prefer=prefer),
        )
        if response.is_error:
            LOG.warning("Supabase Data API returned HTTP %s for %s %s.", response.status_code, method, table)
            raise RuntimeError(f"Supabase Data API returned HTTP {response.status_code} for {table}.")
        return response

    async def _load_sessions(self) -> None:
        response = await self._admin_request(
            "GET", "relay_sessions",
            params={"select": "user_id,device_id,name,kind,expires_at_ms"},
        )
        now_ms = int(time.time() * 1000)
        rows = response.json()
        if not isinstance(rows, list):
            raise RuntimeError("Supabase returned invalid relay session data.")
        self.sessions = {
            str(row["user_id"]): row
            for row in rows
            if isinstance(row, dict)
            and UID_PATTERN.fullmatch(str(row.get("user_id", "")))
            and int(row.get("expires_at_ms", 0)) > now_ms
        }

    async def run(self) -> None:
        self._validate_config()
        await self._load_sessions()
        await self._set_status(True)
        LOG.info("Connected to Supabase. The Windows relay agent is online.")
        poller = asyncio.create_task(self._poll_requests())
        heartbeat = asyncio.create_task(self._heartbeat())
        try:
            done, _ = await asyncio.wait({poller, heartbeat}, return_when=asyncio.FIRST_EXCEPTION)
            for task in done:
                error = task.exception()
                if error:
                    raise error
            raise RuntimeError("Supabase relay background task stopped unexpectedly.")
        finally:
            self.stopping.set()
            poller.cancel()
            heartbeat.cancel()
            for task in list(self.tasks):
                task.cancel()
            await asyncio.gather(poller, heartbeat, *self.tasks, return_exceptions=True)
            await self._set_status(False)
            await self.close()

    async def _heartbeat(self) -> None:
        while not self.stopping.is_set():
            await self._set_status(True)
            try:
                await asyncio.wait_for(self.stopping.wait(), timeout=20)
            except asyncio.TimeoutError:
                pass

    async def _set_status(self, online: bool) -> None:
        try:
            await self._admin_request(
                "POST", "relay_status",
                params={"on_conflict": "status_id"},
                body={"status_id": "agent", "online": online, "updated_at": datetime.now(timezone.utc).isoformat()},
                prefer="resolution=merge-duplicates,return=minimal",
            )
        except Exception as exc:
            if online:
                LOG.warning("Could not update Supabase relay status: %s", exc)

    async def _poll_requests(self) -> None:
        while not self.stopping.is_set():
            try:
                response = await self._admin_request(
                    "GET", "relay_requests",
                    params={
                        "select": "request_id,user_id,payload",
                        "response": "is.null",
                        "order": "created_at.asc",
                        "limit": "20",
                    },
                )
                rows = response.json()
                if not isinstance(rows, list):
                    raise RuntimeError("Supabase returned invalid relay request data.")
                for row in rows:
                    if isinstance(row, dict):
                        payload = row.get("payload")
                        if not isinstance(payload, dict):
                            payload = {}
                        self._schedule_request(str(row.get("user_id", "")), str(row.get("request_id", "")), payload)
                if time.monotonic() - self.last_cleanup > 300:
                    await self._cleanup_old_requests()
                    self.last_cleanup = time.monotonic()
                if not rows:
                    await asyncio.sleep(0.5)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOG.warning("Supabase queue poll failed: %s; retrying shortly.", exc)
                await asyncio.sleep(2)

    async def _cleanup_old_requests(self) -> None:
        cutoff = datetime.fromtimestamp(time.time() - 86400, timezone.utc).isoformat()
        await self._admin_request(
            "DELETE", "relay_requests", params={"created_at": f"lt.{cutoff}"},
        )
        await self._admin_request(
            "DELETE", "relay_sessions", params={"expires_at_ms": f"lt.{int(time.time() * 1000)}"},
        )

    def _schedule_request(self, uid: str, request_id: str, payload: Any) -> None:
        if not UID_PATTERN.fullmatch(uid) or not UID_PATTERN.fullmatch(request_id) or not isinstance(payload, dict):
            return
        if request_id in self.inflight:
            return
        self.inflight.add(request_id)
        task = asyncio.create_task(self._process_request(uid, request_id, payload))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _process_request(self, uid: str, request_id: str, payload: dict) -> None:
        try:
            kind = payload.get("kind")
            if kind == "http":
                result = await self._process_http(uid, payload)
            elif kind == "ws":
                result = await self._process_ws(uid, payload)
            else:
                result = self._error(400, "Unsupported relay request.")
            await self._store_response(uid, request_id, result)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOG.exception("Could not process Supabase relay request %s.", request_id)
            try:
                await self._store_response(uid, request_id, self._error(503, str(exc)[:250]))
            except Exception:
                LOG.warning("Could not store failed relay response %s.", request_id)
        finally:
            self.inflight.discard(request_id)

    async def _store_response(self, uid: str, request_id: str, result: dict) -> None:
        await self._admin_request(
            "PATCH", "relay_requests",
            params={"request_id": f"eq.{request_id}", "user_id": f"eq.{uid}"},
            body={"response": result, "completed_at": datetime.now(timezone.utc).isoformat()},
            prefer="return=minimal",
        )

    async def _process_http(self, uid: str, packet: dict) -> dict:
        method = str(packet.get("method", "GET")).upper()
        target = str(packet.get("path", ""))
        parsed = urlsplit(target)
        if method not in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}:
            return self._error(405, "Unsupported HTTP method.")
        if parsed.scheme or parsed.netloc or not parsed.path.startswith("/api/") or ".." in parsed.path.split("/"):
            return self._error(400, "Invalid API path.")
        try:
            body = base64.b64decode(str(packet.get("body", "")), validate=True)
        except (ValueError, TypeError):
            return self._error(400, "Invalid request body.")
        if len(body) > MAX_BODY_BYTES:
            return self._error(413, "Free relay transfers are limited to 4 MB.")
        lock = self.user_locks.setdefault(uid, asyncio.Lock())
        async with lock:
            if parsed.path in {"/api/auth/login", "/api/auth/pair"}:
                return await self._start_browser_session(uid, parsed.path, body, str(packet.get("content_type", "")))
            context = await self._get_context(uid)
            if context is None:
                return self._error(401, "Sign in to continue.")
            headers = {}
            content_type = str(packet.get("content_type", ""))[:160]
            if content_type:
                headers["Content-Type"] = content_type
            if method not in {"GET", "HEAD", "OPTIONS"}:
                headers["X-CSRF-Token"] = context.csrf_token
            response = await context.client.request(
                method, parsed.path + (f"?{parsed.query}" if parsed.query else ""),
                content=body, headers=headers,
            )
            if response.status_code == 401:
                await self._refresh_browser_context(uid, context)
                response = await context.client.request(
                    method, parsed.path + (f"?{parsed.query}" if parsed.query else ""),
                    content=body, headers=headers,
                )
            result = self._http_result(response)
            if parsed.path == "/api/auth/logout" and response.status_code < 400:
                await self._remove_session(uid)
            elif response.status_code < 400:
                await self._touch_session(uid)
                match = re.fullmatch(r"/api/devices/([^/]+)/revoke", parsed.path)
                if match:
                    await self._revoke_device(match.group(1))
            return result

    async def _start_browser_session(self, uid: str, path: str, body: bytes, content_type: str) -> dict:
        client = httpx.AsyncClient(base_url=LOCAL_HTTP, timeout=45, follow_redirects=False)
        response = await client.post(path, content=body, headers={"Content-Type": content_type or "application/json"})
        result = self._http_result(response)
        if response.status_code >= 400:
            await client.aclose()
            return result
        try:
            payload = response.json()
            device = payload["device"]
            session = {
                "user_id": uid,
                "device_id": str(device["id"]),
                "name": str(device["name"])[:80],
                "kind": str(device["kind"]),
                "expires_at_ms": int(time.time() * 1000) + self.settings.session_ttl_minutes * 60 * 1000,
            }
            csrf = str(payload["csrf_token"])
        except (KeyError, TypeError, ValueError):
            await client.aclose()
            return self._error(502, "Local server returned an invalid sign-in response.")
        old = self.contexts.pop(uid, None)
        if old:
            await old.client.aclose()
        self.sessions[uid] = session
        self.contexts[uid] = BrowserContext(
            client, csrf,
            {"id": session["device_id"], "name": session["name"], "kind": session["kind"]},
            asyncio.Lock(),
        )
        await self._upsert_session(session)
        return result

    async def _upsert_session(self, session: dict[str, Any]) -> None:
        await self._admin_request(
            "POST", "relay_sessions", params={"on_conflict": "user_id"}, body=session,
            prefer="resolution=merge-duplicates,return=minimal",
        )

    async def _get_context(self, uid: str) -> BrowserContext | None:
        session = self.sessions.get(uid)
        if not session or int(session.get("expires_at_ms", 0)) <= time.time() * 1000:
            if session:
                await self._remove_session(uid)
            return None
        context = self.contexts.get(uid)
        if context is not None:
            return context
        client = httpx.AsyncClient(base_url=LOCAL_HTTP, timeout=45, follow_redirects=False)
        response = await client.post("/api/auth/login", json={
            "password": self.settings.admin_password,
            "device_id": session["device_id"],
            "device_name": session["name"],
            "kind": session["kind"],
        })
        if response.status_code != 200:
            await client.aclose()
            await self._remove_session(uid)
            return None
        csrf = str(response.json().get("csrf_token", ""))
        context = BrowserContext(
            client, csrf,
            {"id": session["device_id"], "name": session["name"], "kind": session["kind"]},
            asyncio.Lock(),
        )
        self.contexts[uid] = context
        return context

    async def _refresh_browser_context(self, uid: str, context: BrowserContext) -> None:
        session = self.sessions.get(uid)
        if session is None:
            return
        response = await context.client.post("/api/auth/login", json={
            "password": self.settings.admin_password,
            "device_id": session["device_id"],
            "device_name": session["name"],
            "kind": session["kind"],
        })
        if response.status_code == 200:
            context.csrf_token = str(response.json().get("csrf_token", ""))
            session["expires_at_ms"] = int(time.time() * 1000) + self.settings.session_ttl_minutes * 60 * 1000
            await self._upsert_session(session)

    async def _touch_session(self, uid: str) -> None:
        session = self.sessions.get(uid)
        if session is None:
            return
        now_ms = int(time.time() * 1000)
        refresh_window_ms = max(60_000, self.settings.session_ttl_minutes * 30_000)
        if int(session.get("expires_at_ms", 0)) - now_ms < refresh_window_ms:
            session["expires_at_ms"] = now_ms + self.settings.session_ttl_minutes * 60_000
            await self._upsert_session(session)

    async def _process_ws(self, uid: str, packet: dict) -> dict:
        context = await self._get_context(uid)
        if context is None:
            return {"ok": False, "error": "Sign in to continue."}
        message = packet.get("message")
        if not isinstance(message, dict) or message.get("type") not in ALLOWED_WS_COMMANDS:
            return {"ok": False, "error": "Unsupported desktop command."}
        raw = json.dumps(message, separators=(",", ":"))
        cookies = "; ".join(f"{cookie.name}={cookie.value}" for cookie in context.client.cookies.jar)
        headers = {"Origin": LOCAL_HTTP}
        if cookies:
            headers["Cookie"] = cookies
        async with context.lock:
            async with connect(
                LOCAL_WS, additional_headers=headers, open_timeout=10,
                close_timeout=3, ping_interval=20, ping_timeout=30, max_size=1_000_000,
            ) as socket:
                await socket.recv()
                await socket.send(raw)
                while True:
                    result = json.loads(await socket.recv())
                    if result.get("type") == "ack" and result.get("id") == message.get("id"):
                        if result.get("ok"):
                            await self._touch_session(uid)
                        return result

    async def _remove_session(self, uid: str) -> None:
        self.sessions.pop(uid, None)
        context = self.contexts.pop(uid, None)
        if context:
            await context.client.aclose()
        try:
            await self._admin_request("DELETE", "relay_sessions", params={"user_id": f"eq.{uid}"})
        except Exception:
            pass

    async def _revoke_device(self, device_id: str) -> None:
        for uid, session in list(self.sessions.items()):
            if session.get("device_id") == device_id:
                await self._remove_session(uid)

    @staticmethod
    def _http_result(response: httpx.Response) -> dict:
        body = response.content
        if len(body) > MAX_BODY_BYTES:
            return SupabaseRelayAgent._error(413, "Free relay transfers are limited to 4 MB.")
        headers = {
            name: response.headers[name]
            for name in ("content-type", "content-disposition", "cache-control")
            if name in response.headers
        }
        return {"status": response.status_code, "headers": headers, "body": base64.b64encode(body).decode("ascii")}

    @staticmethod
    def _error(status: int, detail: str) -> dict:
        body = json.dumps({"detail": detail}, separators=(",", ":")).encode("utf-8")
        return {"status": status, "headers": {"content-type": "application/json"}, "body": base64.b64encode(body).decode("ascii")}

    async def close(self) -> None:
        for context in list(self.contexts.values()):
            await context.client.aclose()
        self.contexts.clear()
        await self.db.aclose()


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    agent = SupabaseRelayAgent()
    try:
        await agent.run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    asyncio.run(main())
