from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import secrets
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from websockets.asyncio.client import connect

from backend.config import get_settings

LOCAL_HTTP = "http://127.0.0.1:8000"
LOCAL_WS = "ws://127.0.0.1:8000/ws"
MAX_MESSAGE_BYTES = 20 * 1024 * 1024
LOG = logging.getLogger("relaydesk.agent")


class RemoteAgent:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.local = httpx.AsyncClient(base_url=LOCAL_HTTP, timeout=45, follow_redirects=False)
        self.local_csrf = ""
        self.local_device_id = self._device_id()
        self.remote = None
        self.remote_send_lock = asyncio.Lock()
        self.browser_sockets: dict[str, object] = {}
        self.browser_tasks: dict[str, asyncio.Task] = {}

    def _device_id(self) -> str:
        state = Path.cwd() / "state"
        state.mkdir(parents=True, exist_ok=True)
        path = state / "remote-agent-id.txt"
        try:
            value = path.read_text(encoding="utf-8").strip()
            return str(uuid.UUID(value))
        except (OSError, ValueError):
            value = str(uuid.uuid4())
            path.write_text(value, encoding="utf-8")
            return value

    async def login_local(self) -> None:
        if not self.settings.admin_password:
            raise RuntimeError("ADMIN_PASSWORD is missing in the Windows .env file.")
        response = await self.local.post("/api/auth/login", json={
            "password": self.settings.admin_password,
            "device_id": self.local_device_id,
            "device_name": f"Windows agent · {os.environ.get('COMPUTERNAME', 'PC')}",
            "kind": "desktop",
        })
        if response.status_code != 200:
            raise RuntimeError(f"Local Relaydesk login failed with HTTP {response.status_code}.")
        self.local_csrf = str(response.json().get("csrf_token", ""))

    async def ensure_local_login(self) -> None:
        response = await self.local.get("/api/auth/me")
        if response.status_code == 200:
            self.local_csrf = str(response.json().get("csrf_token", ""))
            return
        await self.login_local()

    async def run(self) -> None:
        relay_url = self.settings.cloud_relay_url.strip().rstrip("/")
        if not relay_url.startswith(("https://", "http://")):
            raise RuntimeError("Set CLOUD_RELAY_URL to the Cloud Run HTTPS URL in .env.")
        if len(self.settings.agent_token) < 32:
            raise RuntimeError("Set AGENT_TOKEN in .env using the value created by deploy-firebase.ps1.")
        websocket_url = relay_url.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/ws/agent"
        delay = 1
        while True:
            try:
                await self.ensure_local_login()
                async with connect(
                    websocket_url,
                    open_timeout=20,
                    close_timeout=5,
                    ping_interval=20,
                    ping_timeout=30,
                    max_size=32_000_000,
                ) as remote:
                    self.remote = remote
                    await remote.send(json.dumps({
                        "type": "agent.auth",
                        "token": self.settings.agent_token,
                        "name": os.environ.get("COMPUTERNAME", "Windows PC"),
                    }))
                    delay = 1
                    LOG.info("Connected to the cloud relay.")
                    async for raw in remote:
                        await self._receive(json.loads(raw))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOG.warning("Relay connection unavailable: %s; retrying in %s seconds.", exc, delay)
            finally:
                self.remote = None
                for task in list(self.browser_tasks.values()):
                    task.cancel()
                self.browser_tasks.clear()
                self.browser_sockets.clear()
            await asyncio.sleep(delay)
            delay = min(30, delay * 2)

    async def _send_remote(self, message: dict) -> None:
        remote = self.remote
        if remote is None:
            raise RuntimeError("Cloud relay connection is down.")
        async with self.remote_send_lock:
            await remote.send(json.dumps(message, separators=(",", ":")))

    async def _receive(self, message: dict) -> None:
        if not isinstance(message, dict):
            return
        kind = message.get("type")
        if kind == "http.forward":
            asyncio.create_task(self._http_forward(message))
        elif kind == "browser.connect":
            browser_id = str(message.get("browser_id", ""))
            if browser_id and browser_id not in self.browser_tasks:
                self.browser_tasks[browser_id] = asyncio.create_task(self._bridge_browser(browser_id))
        elif kind == "browser.command":
            browser_id = str(message.get("browser_id", ""))
            command = message.get("message")
            local_ws = self.browser_sockets.get(browser_id)
            if local_ws is not None and isinstance(command, dict):
                try:
                    await local_ws.send(json.dumps(command, separators=(",", ":")))
                except Exception as exc:
                    await self._send_remote({
                        "type": "browser.event", "browser_id": browser_id,
                        "message": {"type": "ack", "id": command.get("id", "error"), "ok": False, "error": str(exc)[:200]},
                    })
            elif isinstance(command, dict):
                await self._send_remote({
                    "type": "browser.event", "browser_id": browser_id,
                    "message": {"type": "ack", "id": command.get("id", "error"), "ok": False, "error": "Windows control channel is reconnecting."},
                })
        elif kind == "browser.close":
            browser_id = str(message.get("browser_id", ""))
            task = self.browser_tasks.pop(browser_id, None)
            self.browser_sockets.pop(browser_id, None)
            if task is not None:
                task.cancel()

    async def _http_forward(self, message: dict) -> None:
        request_id = str(message.get("id", ""))
        try:
            raw_path = str(message.get("path", ""))
            parsed = urlsplit(raw_path)
            if parsed.scheme or parsed.netloc or not parsed.path.startswith("/api/") or ".." in parsed.path.split("/"):
                raise ValueError("Agent rejected an invalid local API path.")
            body = base64.b64decode(str(message.get("body", "")), validate=True)
            if len(body) > MAX_MESSAGE_BYTES:
                raise ValueError("Remote transfer exceeds the Windows agent limit.")
            method = str(message.get("method", "GET")).upper()
            if method not in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}:
                raise ValueError("Agent rejected an unsupported HTTP method.")
            headers = {}
            content_type = str(message.get("content_type", ""))
            if content_type:
                headers["Content-Type"] = content_type
            if method not in {"GET", "HEAD", "OPTIONS"}:
                if not self.local_csrf:
                    await self.login_local()
                headers["X-CSRF-Token"] = self.local_csrf
            response = await self.local.request(method, parsed.path + (f"?{parsed.query}" if parsed.query else ""), content=body, headers=headers)
            if response.status_code == 401:
                await self.login_local()
                if method not in {"GET", "HEAD", "OPTIONS"}:
                    headers["X-CSRF-Token"] = self.local_csrf
                response = await self.local.request(method, parsed.path + (f"?{parsed.query}" if parsed.query else ""), content=body, headers=headers)
            payload = response.content
            if len(payload) > MAX_MESSAGE_BYTES:
                raise ValueError("Local response is larger than the cloud transfer limit.")
            await self._send_remote({
                "type": "http.response", "id": request_id, "status": response.status_code,
                "content_type": response.headers.get("content-type", "application/octet-stream"),
                "content_disposition": response.headers.get("content-disposition", ""),
                "cache_control": response.headers.get("cache-control", "no-store"),
                "body": base64.b64encode(payload).decode("ascii"),
            })
        except Exception as exc:
            try:
                await self._send_remote({
                    "type": "http.response", "id": request_id, "status": 503,
                    "content_type": "application/json", "body": base64.b64encode(json.dumps({"detail": str(exc)[:250]}).encode()).decode("ascii"),
                })
            except Exception:
                LOG.warning("Could not return a failed proxy response: %s", exc)

    def _cookie_header(self) -> str:
        return "; ".join(f"{cookie.name}={cookie.value}" for cookie in self.local.cookies.jar)

    async def _bridge_browser(self, browser_id: str) -> None:
        current_task = asyncio.current_task()
        try:
            while self.remote is not None and self.browser_tasks.get(browser_id) is current_task:
                try:
                    await self.ensure_local_login()
                    headers = {"Origin": LOCAL_HTTP}
                    cookie = self._cookie_header()
                    if cookie:
                        headers["Cookie"] = cookie
                    async with connect(
                        LOCAL_WS,
                        additional_headers=headers,
                        open_timeout=10,
                        close_timeout=3,
                        ping_interval=20,
                        ping_timeout=30,
                        max_size=32_000_000,
                    ) as local_ws:
                        self.browser_sockets[browser_id] = local_ws
                        await self._send_remote({"type": "browser.ready", "browser_id": browser_id})
                        async for raw in local_ws:
                            await self._send_remote({
                                "type": "browser.event", "browser_id": browser_id,
                                "message": json.loads(raw),
                            })
                    if self.remote is not None and self.browser_tasks.get(browser_id) is current_task:
                        await asyncio.sleep(1)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    LOG.warning("Local control channel for browser %s disconnected: %s", browser_id[:8], exc)
                    if self.remote is not None and self.browser_tasks.get(browser_id) is current_task:
                        await asyncio.sleep(1)
        except asyncio.CancelledError:
            raise
        finally:
            self.browser_sockets.pop(browser_id, None)
            if self.browser_tasks.get(browser_id) is current_task:
                self.browser_tasks.pop(browser_id, None)

    async def close(self) -> None:
        await self.local.aclose()


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    agent = RemoteAgent()
    try:
        await agent.run()
    finally:
        await agent.close()


if __name__ == "__main__":
    asyncio.run(main())
