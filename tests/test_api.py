from __future__ import annotations

import os
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

TEST_STATE = Path.cwd() / "state"
TEST_STATE.mkdir(exist_ok=True)
TEST_FILES = TEST_STATE / "test-files"
shutil.rmtree(TEST_FILES, ignore_errors=True)
TEST_FILES.mkdir(exist_ok=True)
TEST_PASSWORD = "integration-test-password-42"
TEST_DB = TEST_STATE / "test-api.sqlite3"
try:
    TEST_DB.unlink(missing_ok=True)
except OSError:
    pass
os.environ["ADMIN_PASSWORD"] = TEST_PASSWORD
os.environ["SECRET_KEY"] = "integration-test-secret-key-value-0123456789"
os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB.as_posix()}"
os.environ["FILE_ROOTS"] = str(TEST_FILES)
os.environ["MAX_UPLOAD_MB"] = "1"

from backend.main import app  # noqa: E402
from backend.database import engine  # noqa: E402


class ApiIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client_context = TestClient(app)
        cls.client = cls.client_context.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_context.__exit__(None, None, None)
        engine.dispose()
        try:
            TEST_DB.unlink(missing_ok=True)
            TEST_DB.with_suffix(TEST_DB.suffix + "-shm").unlink(missing_ok=True)
            TEST_DB.with_suffix(TEST_DB.suffix + "-wal").unlink(missing_ok=True)
        except OSError:
            pass
        shutil.rmtree(TEST_FILES, ignore_errors=True)

    def test_auth_pairing_csrf_and_reuse(self):
        client = self.client
        denied = client.get("/api/devices")
        self.assertEqual(denied.status_code, 401)

        login = client.post("/api/auth/login", json={
            "password": TEST_PASSWORD,
            "device_id": "67b3ef69-28de-4c70-bb80-4fa361cf9294",
            "device_name": "Test desktop",
            "kind": "desktop",
        })
        self.assertEqual(login.status_code, 200)
        csrf = login.json()["csrf_token"]
        self.assertEqual(client.post("/api/auth/pair-code", json={}).status_code, 403)

        code_response = client.post("/api/auth/pair-code", json={}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(code_response.status_code, 200)
        code = code_response.json()["code"]

        with TestClient(app) as other:
            paired = other.post("/api/auth/pair", json={"code": code, "device_name": "Test phone", "kind": "phone"})
            self.assertEqual(paired.status_code, 200)
            self.assertEqual(other.get("/api/auth/me").json()["device"]["name"], "Test phone")
        with TestClient(app) as another:
            reused = another.post("/api/auth/pair", json={"code": code, "device_name": "Another device"})
            self.assertEqual(reused.status_code, 401)

    def test_authorized_file_root_blocks_traversal(self):
        login = self.client.post("/api/auth/login", json={"password": TEST_PASSWORD, "device_name": "File test"})
        csrf = login.json()["csrf_token"]
        browse = self.client.get("/api/files/browse/root1", params={"path": "../"})
        self.assertEqual(browse.status_code, 403)
        response = self.client.post("/api/files/upload", headers={"X-CSRF-Token": csrf}, data={"root_id": "root1", "directory": ""}, files={"file": ("test.txt", b"safe upload")})
        self.assertEqual(response.status_code, 200)
        self.assertEqual((TEST_FILES / "test.txt").read_bytes(), b"safe upload")
        overwrite = self.client.post("/api/files/upload", headers={"X-CSRF-Token": csrf}, data={"root_id": "root1", "directory": ""}, files={"file": ("test.txt", b"replace")})
        self.assertEqual(overwrite.status_code, 409)
        self.assertEqual((TEST_FILES / "test.txt").read_bytes(), b"safe upload")

    def test_power_input_and_docs(self):
        login = self.client.post("/api/auth/login", json={"password": TEST_PASSWORD, "device_name": "Power test"})
        csrf = login.json()["csrf_token"]
        bad_mac = self.client.post("/api/power/wake", headers={"X-CSRF-Token": csrf}, json={"mac_address": "ZZ:BB:CC:DD:EE:FF"})
        self.assertEqual(bad_mac.status_code, 400)
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        self.assertEqual(self.client.get("/api/openapi.json").status_code, 200)
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertIn("Relaydesk", self.client.get("/").text)
        self.assertEqual(self.client.get("/static/js/app.js").status_code, 200)

    def test_websocket_auth_and_command_ack(self):
        login = self.client.post("/api/auth/login", json={"password": TEST_PASSWORD, "device_name": "Socket test"})
        self.assertEqual(login.status_code, 200)
        with patch("backend.routers.websocket.mouse_service.move_relative", return_value={"x": 11, "y": 19}) as move:
            with self.client.websocket_connect("/ws", headers={"origin": "http://testserver"}) as socket:
                event = socket.receive_json()
                self.assertEqual(event["type"], "device.status")
                socket.send_json({"id": "command-1", "type": "pc.mouse.move_relative", "data": {"dx": 11, "dy": 19}})
                acknowledgement = socket.receive_json()
                self.assertEqual(acknowledgement["type"], "ack")
                self.assertTrue(acknowledgement["ok"])
                self.assertEqual(acknowledgement["id"], "command-1")
                move.assert_called_once_with(11, 19)


class ServiceValidationTests(unittest.TestCase):
    def test_android_input_rejects_shell_metacharacters(self):
        from backend.services.adb_service import type_text

        with self.assertRaises(ValueError):
            type_text("serial", "hello;whoami")

    def test_wake_on_lan_validates_mac_without_sending(self):
        from backend.services.wol_service import send_magic_packet

        with self.assertRaises(ValueError):
            send_magic_packet("invalid")

    def test_keyboard_rejects_non_allowlisted_key_without_desktop_io(self):
        from backend.services.keyboard_service import press_key

        with self.assertRaises(ValueError):
            press_key("win+r;cmd")
