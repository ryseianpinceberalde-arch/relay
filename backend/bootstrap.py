from __future__ import annotations

import getpass
import secrets
import sys
from pathlib import Path


def main() -> int:
    if sys.version_info < (3, 12):
        print("Python 3.12 or later is required.", file=sys.stderr)
        return 2
    env_path = Path(".env")
    if env_path.exists():
        print(".env already exists. Edit it directly if you need to change your settings.")
        return 0
    print("Create the local dashboard administrator password.")
    print("Use 12 or more characters; supported characters: letters, numbers, _ ! @ # % + = -")
    password = getpass.getpass("Password: ")
    confirmation = getpass.getpass("Confirm password: ")
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_!@#%+=-")
    if len(password) < 12 or len(password) > 128 or any(char not in allowed for char in password):
        print("Password must be 12 to 128 characters and use only the listed characters.", file=sys.stderr)
        return 2
    if password != confirmation:
        print("Passwords did not match.", file=sys.stderr)
        return 2
    secret = secrets.token_urlsafe(48)
    content = (
        f"ADMIN_PASSWORD={password}\n"
        f"SECRET_KEY={secret}\n"
        "DATABASE_URL=sqlite:///./state/remote_control.sqlite3\n"
        "SESSION_TTL_MINUTES=720\n"
        "HOST=0.0.0.0\n"
        "PORT=8000\n"
        "MAX_UPLOAD_MB=50\n"
        "ADB_PATH=adb\n"
        "SCRCPY_PATH=scrcpy\n"
        "ALLOWED_ANDROID_PACKAGES=com.android.settings,com.android.chrome\n"
        "FIREBASE_API_KEY=\n"
        "FIREBASE_DATABASE_URL=\n"
        "FIREBASE_AGENT_UID=\n"
        "FIREBASE_AGENT_REFRESH_TOKEN=\n"
        "# Optional: semicolon-separated absolute folder paths, e.g. C:\\Users\\Name\\Downloads;C:\\Users\\Name\\Documents\n"
        "FILE_ROOTS=\n"
        "COOKIE_SECURE=false\n"
    )
    env_path.write_text(content, encoding="utf-8")
    try:
        env_path.chmod(0o600)
    except OSError:
        pass
    print("Created .env. Keep it private; it contains the dashboard password and signing secret.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
