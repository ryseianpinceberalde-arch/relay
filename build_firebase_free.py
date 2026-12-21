from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path


ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "frontend"
OUTPUT = ROOT / "firebase-public"
RULE_TEMPLATE = ROOT / "database.rules.template.json"
RULE_OUTPUT = ROOT / "database.rules.json"
UID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the no-billing Firebase Hosting and Realtime Database relay files.")
    parser.add_argument("--firebase-config", required=True, help="Firebase Web SDK config JSON exported by the Firebase CLI")
    parser.add_argument("--agent-uid", required=True, help="Anonymous Firebase Auth UID reserved for the Windows agent")
    args = parser.parse_args()

    if not UID_PATTERN.fullmatch(args.agent_uid):
        raise SystemExit("Invalid Firebase agent UID.")
    firebase_config = json.loads(Path(args.firebase_config).read_text(encoding="utf-8"))
    for field in ("projectId", "apiKey", "authDomain", "databaseURL"):
        if not isinstance(firebase_config.get(field), str) or not firebase_config[field]:
            raise SystemExit(f"Firebase SDK config is missing {field}. Create the Realtime Database first.")
    if not firebase_config["databaseURL"].startswith("https://"):
        raise SystemExit("The Firebase Realtime Database URL must use HTTPS.")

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
        "mode": "firebase-rtdb",
        "remote": True,
        "uploadLimitMb": 4,
        "apiKey": firebase_config["apiKey"],
        "authDomain": firebase_config["authDomain"],
        "databaseUrl": firebase_config["databaseURL"].rstrip("/"),
        "projectId": firebase_config["projectId"],
    }
    (OUTPUT / "static" / "js" / "relay-config.js").write_text(
        "window.RELAY_CONFIG = " + json.dumps(relay_config, separators=(",", ":")) + ";\n",
        encoding="utf-8",
    )

    template = RULE_TEMPLATE.read_text(encoding="utf-8")
    rules_text = template.replace("__AGENT_UID__", args.agent_uid)
    json.loads(rules_text)
    RULE_OUTPUT.write_text(rules_text + "\n", encoding="utf-8")
    print(f"Built Spark Hosting files and database rules for {firebase_config['projectId']}.")


if __name__ == "__main__":
    main()
