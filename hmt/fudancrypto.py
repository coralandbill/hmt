from __future__ import annotations

import json
import subprocess
from functools import lru_cache
from pathlib import Path

from .jsdecrypt import DecryptError, find_node

_SCRIPT = Path(__file__).resolve().parent / "jscrypto" / "fudan.js"


@lru_cache(maxsize=1)
def _node() -> str:
    return find_node()


def _run(cmd: dict) -> dict:
    try:
        proc = subprocess.run(
            [_node(), _SCRIPT],
            input=json.dumps(cmd),
            text=True,
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DecryptError(f"调用 node 失败：{exc}") from exc
    if proc.returncode != 0:
        raise DecryptError((proc.stderr or "crypto failed").strip()[:300])
    return json.loads(proc.stdout)


def generate_rsa() -> dict:
    return _run({"op": "genrsa"})


def encrypt(text: str, public_key: str) -> str:
    proc = subprocess.run(
        [_node(), _SCRIPT],
        input=json.dumps({"op": "encrypt", "text": text, "publicKey": public_key}),
        text=True,
        capture_output=True,
        timeout=30,
    )
    if proc.returncode != 0:
        raise DecryptError((proc.stderr or "encrypt failed").strip()[:300])
    return proc.stdout


def decrypt_many(items: list, private_key: str) -> list:
    try:
        proc = subprocess.run(
            [_node(), str(_SCRIPT)],
            input=json.dumps(
                {"op": "decrypt", "items": items, "privateKey": private_key}
            ),
            text=True,
            capture_output=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DecryptError(f"调用 node 解密失败：{exc}") from exc
    if proc.returncode != 0:
        raise DecryptError((proc.stderr or "decrypt failed").strip()[:300])
    return json.loads(proc.stdout)
