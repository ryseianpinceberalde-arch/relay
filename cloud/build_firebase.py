from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "frontend"
OUTPUT = ROOT / "firebase-public"


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the Firebase Hosting files for Relaydesk.")
    parser.add_argument("--relay-url", required=True, help="HTTPS URL reported by the deployed Cloud Run service")
    args = parser.parse_args()
    relay_url = args.relay_url.rstrip("/")
    if not relay_url.startswith("https://"):
        raise SystemExit("The Cloud Run relay URL must use HTTPS.")
    websocket_url = "wss://" + relay_url.removeprefix("https://")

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
    config = {
        "remote": True,
        "websocketUrl": websocket_url,
        "uploadLimitMb": 18,
    }
    (OUTPUT / "static" / "js" / "relay-config.js").write_text(
        "window.RELAY_CONFIG = " + json.dumps(config, separators=(",", ":")) + ";\n",
        encoding="utf-8",
    )
    print(f"Built Firebase Hosting files in {OUTPUT}")


if __name__ == "__main__":
    main()
