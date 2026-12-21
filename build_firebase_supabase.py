from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path


ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "frontend"
OUTPUT = ROOT / "firebase-public"
UID_PATTERN = re.compile(r"^[a-z0-9-]+\.supabase\.co$", re.IGNORECASE)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Firebase Hosting files configured for a Supabase relay.")
    parser.add_argument("--supabase-url", required=True)
    parser.add_argument("--publishable-key", required=True)
    args = parser.parse_args()

    supabase_url = args.supabase_url.rstrip("/")
    if not supabase_url.startswith("https://") or not UID_PATTERN.fullmatch(supabase_url.removeprefix("https://")):
        raise SystemExit("SUPABASE_URL must be an HTTPS Supabase project URL.")
    if not args.publishable_key:
        raise SystemExit("SUPABASE_PUBLISHABLE_KEY is missing.")

    expected = (ROOT / "firebase-public").resolve()
    if OUTPUT.resolve() != expected or ROOT not in expected.parents:
        raise SystemExit("Refusing to build outside the project firebase-public directory.")
    if OUTPUT.exists():
        shutil.rmtree(OUTPUT)
    OUTPUT.mkdir(parents=True)
    shutil.copy2(SOURCE / "index.html", OUTPUT / "index.html")
    shutil.copy2(SOURCE / "login.html", OUTPUT / "login.html")
    shutil.copytree(SOURCE / "css", OUTPUT / "static" / "css")
    shutil.copytree(SOURCE / "js", OUTPUT / "static" / "js")

    relay_config = {
        "mode": "supabase-poll",
        "remote": True,
        "uploadLimitMb": 4,
        "supabaseUrl": supabase_url,
        "publishableKey": args.publishable_key,
    }
    (OUTPUT / "static" / "js" / "relay-config.js").write_text(
        "window.RELAY_CONFIG = " + json.dumps(relay_config, separators=(",", ":")) + ";\n",
        encoding="utf-8",
    )
    print("Built Firebase Hosting files for the Supabase relay.")


if __name__ == "__main__":
    main()
