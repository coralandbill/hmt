from __future__ import annotations

import glob
import os
import shutil
import subprocess
from pathlib import Path


class DecryptError(Exception):
    pass


_SCRIPT = Path(__file__).resolve().parent / "decrypt" / "decrypt.js"


def find_node() -> str:
    """Finder 启动的 app 没有 shell 的 PATH，这里手动找 node。"""
    env = os.environ.get("HMT_NODE")
    if env and Path(env).is_file():
        return env
    found = shutil.which("node")
    if found:
        return found

    home = Path.home()
    patterns = [
        home / ".nvm" / "versions" / "node" / "*" / "bin" / "node",
        home / ".volta" / "bin" / "node",
        home / ".fnm" / "node-versions" / "*" / "installation" / "bin" / "node",
        home / ".local" / "share" / "fnm" / "node-versions" / "*" / "installation" / "bin" / "node",
        Path("/opt/homebrew/bin/node"),
        Path("/usr/local/bin/node"),
        Path("/usr/bin/node"),
    ]
    candidates = []
    for pattern in patterns:
        candidates.extend(glob.glob(str(pattern)))
    candidates = [c for c in candidates if os.access(c, os.X_OK)]
    if not candidates:
        raise DecryptError(
            "找不到 node。这个接口的响应是加密的，需要 Node.js 来解密；"
            "请安装 Node，或设置 HMT_NODE 指向 node 可执行文件。"
        )
    return sorted(candidates)[-1]


def decrypt_body(raw: str) -> str:
    if not raw:
        raise DecryptError("响应为空")
    node = find_node()
    try:
        proc = subprocess.run(
            [node, str(_SCRIPT)],
            input=raw,
            text=True,
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DecryptError(f"调用 node 解密失败：{exc}") from exc
    if proc.returncode != 0:
        raise DecryptError((proc.stderr or "解密失败").strip()[:300])
    return proc.stdout
