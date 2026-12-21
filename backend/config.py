from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    admin_password: str = ""
    secret_key: str = ""
    database_url: str = "sqlite:///./state/remote_control.sqlite3"
    session_ttl_minutes: int = Field(default=720, ge=5, le=10080)
    host: str = "0.0.0.0"
    port: int = Field(default=8000, ge=1, le=65535)
    cookie_secure: bool = False
    file_roots: str = ""
    max_upload_mb: int = Field(default=50, ge=1, le=500)
    adb_path: str = "adb"
    scrcpy_path: str = "scrcpy"
    allowed_android_packages: str = "com.android.settings,com.android.chrome"
    cloud_relay_url: str = ""
    agent_token: str = ""
    firebase_api_key: str = ""
    firebase_database_url: str = ""
    firebase_agent_uid: str = ""
    firebase_agent_refresh_token: str = ""

    def validate_secrets(self) -> None:
        if len(self.admin_password) < 12 or self.admin_password.startswith("replace-with-"):
            raise RuntimeError("Set ADMIN_PASSWORD to a unique password with at least 12 characters in .env.")
        if len(self.secret_key) < 32 or self.secret_key.startswith("replace-with-"):
            raise RuntimeError("Set SECRET_KEY to a random value with at least 32 characters in .env.")

    def configured_roots(self) -> list[tuple[str, Path]]:
        if self.file_roots.strip():
            raw_roots = [part.strip().strip('"') for part in self.file_roots.split(";") if part.strip()]
        else:
            home = Path.home()
            raw_roots = [str(home / name) for name in ("Downloads", "Documents", "Desktop")]

        roots: list[tuple[str, Path]] = []
        seen: set[str] = set()
        for raw in raw_roots:
            expanded = os.path.expandvars(os.path.expanduser(raw))
            path = Path(expanded).resolve()
            key = str(path).casefold()
            if key in seen or not path.exists() or not path.is_dir():
                continue
            seen.add(key)
            label = path.name or str(path)
            roots.append((f"root{len(roots) + 1}", path))
        return roots

    def android_package_allowlist(self) -> set[str]:
        return {item.strip() for item in self.allowed_android_packages.split(",") if item.strip()}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
