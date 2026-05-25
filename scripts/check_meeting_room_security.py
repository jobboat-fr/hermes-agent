#!/usr/bin/env python3
"""Static security guardrails for the Hermes meeting-room adapter."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def uncommented_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def main() -> int:
    server = read("adapters/meeting_room/server.py")
    security = read("adapters/meeting_room/security.py")
    evidence = read("adapters/meeting_room/evidence_store.py")
    tavus = read("adapters/meeting_room/tavus.py")
    dockerfile = read("docker/meeting-room/Dockerfile")
    compose = read("docker/meeting-room/docker-compose.yml")
    tool = read("tools/meeting_room_tool.py")

    required = {
        "server enforces production token": "MEETING_ROOM_REQUIRE_TOKEN" in server
        and "hmac.compare_digest" in server,
        "server disables docs in production": "docs_url=None if is_production_mode()" in server,
        "server caps request body size": "MAX_REQUEST_BYTES" in server and "REQUEST_TOO_LARGE" in server,
        "security validates base64 strictly": "base64.b64decode(encoded, validate=True)" in security,
        "security rejects path escapes": "assert_under_root" in security,
        "evidence uses path containment": "security.assert_under_root" in evidence,
        "tavus redacts provider errors": "redact_secret" in tavus and "_clean_error" in tavus,
        "tavus requires https base url": "Tavus base URL must use https" in tavus,
        "native tool validates room ids": "checked_room_id" in tool,
        "container runs non-root": "USER hermes" in dockerfile,
        "container requires auth by default": "MEETING_ROOM_REQUIRE_TOKEN=true" in dockerfile,
        "compose binds localhost only": '"127.0.0.1:8790:8790"' in compose,
        "compose is read-only": "read_only: true" in compose,
        "compose drops linux capabilities": "cap_drop:" in compose and "- ALL" in compose,
        "compose prevents privilege escalation": "no-new-privileges:true" in compose,
    }

    failures = [name for name, passed in required.items() if not passed]

    for line in uncommented_lines(compose):
        if "0.0.0.0:8790" in line or (":8790:8790" in line and "127.0.0.1" not in line):
            failures.append("compose must not publish meeting-room on a public interface")
            break

    if failures:
        print("Meeting-room security guardrails failed:")
        for failure in failures:
            print(f" - {failure}")
        return 1

    print("Meeting-room security guardrails passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
