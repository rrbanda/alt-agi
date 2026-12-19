"""Mint 1-hour GitHub App installation tokens for rrbanda/alt-agi (the engineer's identity).

Runs in the mint init container (``mint-once``) and sidecar (``mint-loop``), which alone mount the
App key (/opt/app-key: app-id, installation-id, private-key). Writes 0400 ``git-credentials`` and
``netrc`` atomically into /opt/engineer-secrets, which the agent container mounts read-only.
Never prints a token or the key. Needs PyJWT + cryptography (installed in the engineer image).
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from alt_agi.engineer import config

KEY_DIR = Path(os.environ.get("ENGINEER_APP_KEY_DIR", "/opt/app-key"))
OUT = Path(os.environ.get("ENGINEER_SECRETS_DIR", "/opt/engineer-secrets"))
EVERY = 1800  # tokens live 60 min; refresh at 30


def mint() -> str:
    import jwt  # noqa: PLC0415 — only the mint containers need PyJWT

    app_id = (KEY_DIR / "app-id").read_text().strip()
    inst = (KEY_DIR / "installation-id").read_text().strip()
    now = int(time.time())
    assertion = jwt.encode(
        {"iat": now - 60, "exp": now + 540, "iss": app_id}, (KEY_DIR / "private-key").read_text(), algorithm="RS256"
    )
    req = urllib.request.Request(
        f"{config.API}/app/installations/{inst}/access_tokens",
        method="POST",
        data=json.dumps({"repositories": [config.REPO.split("/")[1]]}).encode(),
        headers={"Authorization": f"Bearer {assertion}", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:  # fixed https://api.github.com
        return str(json.load(resp)["token"])


def _write(name: str, content: str) -> None:
    tmp = OUT / f".{name}.tmp"
    tmp.write_text(content)
    tmp.chmod(0o400)
    os.replace(tmp, OUT / name)


def once() -> None:
    token = mint()
    _write("git-credentials", f"https://x-access-token:{token}@github.com\n")
    _write(
        "netrc",
        f"machine github.com login x-access-token password {token}\n"
        f"machine api.github.com login x-access-token password {token}\n",
    )
    print("token refreshed", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), flush=True)


def main(loop: bool) -> int:
    while True:
        try:
            once()
        except (urllib.error.URLError, OSError, KeyError, ValueError) as exc:
            print("token refresh failed:", type(exc).__name__, getattr(exc, "code", ""), flush=True)
            if not loop:
                return 1
        if not loop:
            return 0
        time.sleep(EVERY)


if __name__ == "__main__":
    sys.exit(main("--loop" in sys.argv))
