"""Fetch the official Live2D Cubism 4/5 Web Core into build/vendor/ (gitignored).

Keeps proprietary Live2D SDK binaries out of MIT source control while letting
local Electron/Web development and portable builds run completely offline.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys
import urllib.request

OFFICIAL_URL = "https://cubism.live2d.com/sdk-web/cubismcore/live2dcubismcore.min.js"
DEFAULT_DEST = Path(__file__).resolve().parent.parent / "build" / "vendor" / "live2dcubismcore.min.js"


def fetch_cubism_core(dest: Path = DEFAULT_DEST, *, force: bool = False) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size > 10_000 and not force:
        return dest
    req = urllib.request.Request(OFFICIAL_URL, headers={"User-Agent": "PersonAI-Assistant/0.3"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = resp.read()
    if len(data) < 10_000 or b"Live2DCubismCore" not in data:
        raise RuntimeError("下载的 live2dcubismcore.min.js 校验失败（内容不完整）")
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(dest)
    digest = hashlib.sha256(data).hexdigest()
    print(f"Downloaded {dest} ({len(data)} bytes, sha256={digest[:16]}...)")
    return dest


if __name__ == "__main__":
    force = "--force" in sys.argv[1:]
    target = fetch_cubism_core(force=force)
    print(f"Ready: {target}")
