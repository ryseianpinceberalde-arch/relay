from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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
LOG = logging.getLogger("relaydesk.firebase-agent")


@dataclass
class BrowserContext:
    client: httpx.AsyncClient
    csrf_token: str
    device: dict[str, str]
    lock: asyncio.Lock


class FirebaseRelayAgent:
    """Windows-side bridge using only Firebase Spark services and the local API."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.database_url = self.settings.firebase_database_url.rstrip("/")
        self.api_key = self.settings.firebase_api_key
        self.agent_uid = self.settings.firebase_agent_uid
        self.refresh_token = self.settings.firebase_agent_refresh_token
        self.id_token = ""
        self.token_expires_at = 0.0
        self.auth_lock = asyncio.Lock()
        self.db = httpx.AsyncClient(timeout=httpx.Timeout(connect=20, read=None, write=30, pool=30), follow_redirects=True)
        self.sessions: dict[str, dict[str, Any]] = {}
        self.contexts: dict[str, BrowserContext] = {}
        self.user_locks: dict[str, asyncio.Lock] = {}
        self.inflight: set[tuple[str, str]] = set()
        self.tasks: set[asyncio.Task] = set()
        self.stopping = asyncio.Event()

    def _validate_config(self) -> None:
        if not self.api_key or not self.database_url.startswith("https://"):
            raise RuntimeError("Firebase API key and Realtime Database URL are missing from .env.")
        if not UID_PATTERN.fullmatch(self.agent_uid) or not self.refresh_token:
            raise RuntimeError("Firebase agent UID or refresh token is missing from .env. Run deploy-firebase-free.ps1 first.")
        if not self.settings.admin_password:
            raise RuntimeError("ADMIN_PASSWORD is missing from the Windows .env file.")

    async def refresh_auth(self) -> None:
        async with self.auth_lock:
            if self.id_token and time.time() < self.token_expires_at - 120:
                return
            response = await self.db.post(
                "https://securetoken.googleapis.com/v1/token",
                params={"key": self.api_key},
                data={"grant_type": "refresh_token", "refresh_token": self.refresh_token},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if response.is_error:
                raise RuntimeError("Could not refresh the Firebase agent sign-in. Run the free Firebase deploy script again.")
            result = response.json()
            if result.get("user_id") != self.agent_uid:
                raise RuntimeError("Firebase agent token does not match the UID in the deployed security rules.")
            self.id_token = str(result["id_token"])
            refreshed_token = str(result.get("refresh_token", self.refresh_token))
            if refreshed_token != self.refresh_token:
                await asyncio.to_thread(self._persist_refresh_token, refreshed_token)
                self.refresh_token = refreshed_token
            self.token_expires_at = time.time() + int(result.get("expires_in", "3600"))

    @staticmethod
    def _persist_refresh_token(token: str) -> None:
        env_path = Path(__file__).resolve().parent.parent / ".env"
        if not env_path.is_file():
            raise RuntimeError("Cannot save the refreshed Firebase agent token. Keep the project .env file in place.")
        lines = env_path.read_text(encoding="utf-8").splitlines()
        prefix = "FIREBASE_AGENT_REFRESH_TOKEN="
        replacement = prefix + token
        found = False
        for index, line in enumerate(lines):
            if line.startswith(prefix):
                lines[index] = replacement
                found = True
        if not found:
            lines.append(replacement)
        temporary = env_path.with_name(".env.relaydesk.tmp")
        temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(temporary, env_path)

    def _db_url(self, path: str) -> str:
        safe = "/".join(part for part in path.strip("/").split("/") if part)
        return f"{self.database_url}/{safe}.json" if safe else f"{self.database_url}/.json"

    async def db_request(self, method: str, path: str, *, json_body: Any = None) -> httpx.Response:
        await self.refresh_auth()
        response = await self.db.request(
            method, self._db_url(path), params={"auth": self.id_token}, json=json_body,
        )
        if response.status_code == 401:
            self.id_token = ""
            await self.refresh_auth()
            response = await self.db.request(
                method, self._db_url(path), params={"auth": self.id_token}, json=json_body,
            )
        if response.is_error:
            raise RuntimeError(f"Firebase Realtime Database returned HTTP {response.status_code}.")
        return response

    async def db_get(self, path: str) -> Any:
        return (await self.db_request("GET", path)).json()

    async def db_put(self, path: str, value: Any) -> None:
        await self.db_request("PUT", path, json_body=value)

    async def db_delete(self, path: str) -> None:
        await self.db_request("DELETE", path)

    async def run(self) -> None:
        self._validate_config()
        self.sessions = await self.db_get("sessions") or {}
        self.sessions = {
            uid: value for uid, value in self.sessions.items()
            if UID_PATTERN.fullmatch(uid) and isinstance(value, dict) and int(value.get("expires_at_ms", 0)) > time.time() * 1000
        }
        await self._set_status(True)
        LOG.info("Connected to Firebase Realtime Database as the Windows relay agent.")
        listener = asyncio.create_task(self._listen_requests())
        heartbeat = asyncio.create_task(self._heartbeat())
        try:
            done, _ = await asyncio.wait({listener, heartbeat}, return_when=asyncio.FIRST_EXCEPTION)
            for task in done:
                error = task.exception()
                if error:
                    raise error
            raise RuntimeError("Firebase relay background task stopped unexpectedly.")
        finally:
            self.stopping.set()
            listener.cancel()
            heartbeat.cancel()
            for task in list(self.tasks):
                task.cancel()
            await asyncio.gather(listener, heartbeat, *self.tasks, return_exceptions=True)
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
            await self.db_put("status/agent", {
                "online": online,
                "last_seen": int(time.time() * 1000),
            })
        except Exception as exc:
            if online:
                LOG.warning("Could not update Firebase relay status: %s", exc)

    async def _listen_requests(self) -> None:
        delay = 1
        while not self.stopping.is_set():
            try:
                await self.refresh_auth()
                async with self.db.stream(
                    "GET", self._db_url("requests"), params={"auth": self.id_token},
                    headers={"Accept": "text/event-stream"},
                ) as response:
                    if response.is_error:
                        raise RuntimeError(f"Firebase request stream returned HTTP {response.status_code}.")
                    delay = 1
                    event_name = "message"
                    data_lines: list[str] = []
                    async for line in response.aiter_lines():
                        if line.startswith("event:"):
                            event_name = line[6:].strip()
                        elif line.startswith("data:"):
                            data_lines.append(line[5:].lstrip())
                        elif not line and data_lines:
                            raw = "\n".join(data_lines)
                            data_lines.clear()
                            if event_name in {"put", "patch"}:
                                try:
                                    self._handle_database_event(json.loads(raw))
                                except json.JSONDecodeError:
                                    LOG.warning("Ignored malformed Firebase stream event.")
                            event_name = "message"
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOG.warning("Firebase request stream disconnected: %s; reconnecting in %s seconds.", exc, delay)
                try:
                    await asyncio.wait_for(self.stopping.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
                delay = min(30, delay * 2)

    def _handle_database_event(self, event: Any) -> None:
        if not isinstance(event, dict):
            return
        path = event.get("path", "/")
        data = event.get("data")
        if not isinstance(path, str) or data is None:
            return
        parts = [part for part in path.strip("/").split("/") if part]
        if not parts and isinstance(data, dict):
            for uid, requests in data.items():
                self._schedule_user_requests(uid, requests)
        elif len(parts) == 1 and isinstance(data, dict):
            self._schedule_user_requests(parts[0], data)
        elif len(parts) == 2 and isinstance(data, dict):
            self._schedule_request(parts[0], parts[1], data)

    def _schedule_user_requests(self, uid: str, requests: Any) -> None:
        if not UID_PATTERN.fullmatch(str(uid)) or not isinstance(requests, dict):
            return
        for request_id, payload in requests.items():
            if isinstance(payload, dict):
                self._schedule_request(str(uid), str(request_id), payload)

    def _schedule_request(self, uid: str, request_id: str, payload: dict) -> None:
        if not UID_PATTERN.fullmatch(uid) or not UID_PATTERN.fullmatch(request_id):
            return
        key = (uid, request_id)
        if key in self.inflight:
            return
        self.inflight.add(key)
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
            await self.db_put(f"responses/{uid}/{request_id}", result)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOG.exception("Could not process Firebase relay request %s.", request_id)
            try:
                await self.db_put(f"responses/{uid}/{request_id}", self._error(503, str(exc)[:250]))
            except Exception:
                LOG.warning("Could not store failed relay response %s.", request_id)
        finally:
            try:
                await self.db_delete(f"requests/{uid}/{request_id}")
            except Exception:
                pass
            self.inflight.discard((uid, request_id))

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
                match = re.fullmatch(r"/api/devices/([^/]+)/revoke", parsed.path)
                if match:
                    await self._revoke_device(match.group(1))
            return result

    async def _start_browser_session(self, uid: str, path: str, body: bytes, content_type: str) -> dict:
        client = httpx.AsyncClient(base_url=LOCAL_HTTP, timeout=45, follow_redirects=False)
        headers = {"Content-Type": content_type or "application/json"}
        response = await client.post(path, content=body, headers=headers)
        result = self._http_result(response)
        if response.status_code >= 400:
            await client.aclose()
            return result
        try:
            payload = response.json()
            device = payload["device"]
            session = {
                "active": True,
                "expires_at_ms": int(time.time() * 1000) + self.settings.session_ttl_minutes * 60 * 1000,
                "device_id": str(device["id"]),
                "name": str(device["name"])[:80],
                "kind": str(device["kind"]),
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
            client,
            csrf,
            {"id": session["device_id"], "name": session["name"], "kind": session["kind"]},
            asyncio.Lock(),
        )
        await self.db_put(f"sessions/{uid}", session)
        return result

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
            await self.db_put(f"sessions/{uid}", session)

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
                await socket.recv()  # Initial device.status event.
                await socket.send(raw)
                while True:
                    result = json.loads(await socket.recv())
                    if result.get("type") == "ack" and result.get("id") == message.get("id"):
                        return result

    async def _remove_session(self, uid: str) -> None:
        self.sessions.pop(uid, None)
        context = self.contexts.pop(uid, None)
        if context:
            await context.client.aclose()
        try:
            await self.db_delete(f"sessions/{uid}")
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
            return FirebaseRelayAgent._error(413, "Free relay transfers are limited to 4 MB.")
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
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    agent = FirebaseRelayAgent()
    try:
        await agent.run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    asyncio.run(main())
