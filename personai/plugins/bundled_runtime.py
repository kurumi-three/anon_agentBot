"""The Python runtime shipped with the Windows portable build (decision 0008).

Sandboxed python-stdio plugins need an interpreter that holds nothing but the
official embeddable distribution: no third-party packages, no site-packages, no
developer ``.venv``. The portable build ships one fixed version in its own
versioned directory next to ``PersonAI.exe``, replaced only by a new app
version. This module pins that runtime: where it comes from, the archive's
SHA-256, and every file it unpacks to, so the build and the app both check that
the directory is exactly that and nothing else.

Shipping the runtime only supplies it. Whether plugins run sandboxed is still
the host's explicit choice (``tools.pluginIsolation``).
"""
from __future__ import annotations

import hashlib
import os
import sys
import threading
from pathlib import Path

VERSION = "3.13.17"
DIRECTORY = f"python-{VERSION}"
ARCHIVE = f"python-{VERSION}-embed-amd64.zip"
SOURCE_URL = f"https://www.python.org/ftp/python/{VERSION}/{ARCHIVE}"
# Matches the python.org 3.13.17 release page.
ARCHIVE_SHA256 = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"

# Every file in the archive, which has no folders: size and SHA-256.
# python313._pth keeps the official default (python313.zip and ".", no site).
FILES: dict[str, tuple[int, str]] = {
    "_asyncio.pyd": (72928, "0e53f227048492830bf0328bbc3bebc336268821c88c1da1ba1711855b51cd01"),
    "_bz2.pyd": (86752, "0adf0680f54eec173401230df0aa561aa188c7f4d40e5f2ba790d333c6057d8d"),
    "_ctypes.pyd": (134368, "487d9041455132d74ed26c0eae514675c31010a926db0cd6c6f391fcccc66c42"),
    "_decimal.pyd": (286432, "7e8e5d026e22be2669b2ac6175fece6b7fbe2faf1e456fa4785130832d244955"),
    "_elementtree.pyd": (136416, "5436c3d722e4b7709d20cb9bbb8385253337651417cc6a5d447f7b9e8a9da7a9"),
    "_hashlib.pyd": (69344, "fc9075f3a836fdcbb826b541f4d1e9382d84c73f830f5f51f8ca3b9ccb9d42cb"),
    "_lzma.pyd": (159456, "09596ee41dadfabe006429f1cbb7505a3006daa80206ae2dd2d0d8d5936b6229"),
    "_multiprocessing.pyd": (38112, "56bc0f253e74f965d5565377e40737093ee084a8ca4b4347f2f6bb9c15661c6d"),
    "_overlapped.pyd": (57568, "b2dcaefadf6194783f24184fd074b83983091d46c6b50e88dc8a652a8569d614"),
    "_queue.pyd": (35552, "aa1bc394ac6ed619b2525e631665431e9fbd798cd7d8374755efed9c3d325539"),
    "_socket.pyd": (86752, "03ac131ec3fa4c550d36fa7c5cad3601cbe6c8f18e1a65b9bd8a65ce1131f9e1"),
    "_sqlite3.pyd": (131296, "721707b1a66b51e2c1a3be964f4d5d0c6eb89dc6671b8ea121a10d46f5041338"),
    "_ssl.pyd": (190688, "74bfe7a396737cf5910cf4a789d9cf4263ba6ba93c994ce8d5e2f61fa972097d"),
    "_uuid.pyd": (27872, "0d7589ac0965d1ad7b19bcdfddc726eefa5896aafa6702d68dc9ca6cd58820dc"),
    "_wmi.pyd": (39648, "927aab8eef564d2dee1bbcf8e11f488789f664eafb4a0d2aacd99e224be2f10a"),
    "_zoneinfo.pyd": (51424, "12603a4fd550248d86c41d6faef73c77b27e20ccf6a942cea1329ae393742e8b"),
    "libcrypto-3.dll": (6021880, "75495fe0e079ab00d49be740d3c710a0b94e3f74f9648cb7cc9f768fc7f52319"),
    "libffi-8.dll": (39696, "eff52743773eb550fcc6ce3efc37c85724502233b6b002a35496d828bd7b280a"),
    "libssl-3.dll": (1308920, "8957182a9c385bfd9f3f790921de2ddc614cf91f99edbed4e9e5446a46504e32"),
    "LICENSE.txt": (33861, "62bec384df47b0328307db41455ff6ea2559e5546b394ac69148561b21703120"),
    "pyexpat.pyd": (200416, "4095f444c5d0fe9d24c1a46a8630459f8488c5392dc82be9af67f4045ea9c368"),
    "python.cat": (578418, "5680216e77e9b59bb555284dd4a754706203ad1e7c617dd6dc5f4b4e94ec6c9f"),
    "python.exe": (105696, "7c2fc2b303a4ee3cc14cc17b47bc6e8bca98c78792edd123b846a560da44b203"),
    "python3.dll": (72416, "a45d898ba8b796f1883fc2fcd55e4736163dfb7cea825d52e3477f1957dfb45a"),
    "python313._pth": (80, "35ddf94682ff9aa713a8d63557242ad00f3f28fdd39337f02c3bda4c0f791577"),
    "python313.dll": (6142688, "26026530507a7389e7892ce130e7c1753b32a2df03ec3721d45ad8c1705d40eb"),
    "python313.zip": (3837054, "58af5bf33dcfdedf72f60b0926fdb619cc2960c9d4200677531d35f626c8ee24"),
    "pythonw.exe": (104160, "9c1437a2e692e9ec9d8b9eb0fd8a6432f8376510ac81b174437ad6a216c2c84b"),
    "select.pyd": (32992, "f2b8f6008d9e8697700b73fd645a76d83e096e8214a6e31e644de32f56122f6a"),
    "sqlite3.dll": (1584864, "9044e1dea980cd0514dc2e266e039320e35b00c6326fd2c2d14c6b3301c8518d"),
    "unicodedata.pyd": (712416, "541f46cf1ab49239b008a563eee6762086c7288f64631cb5cf59451cf22fc70c"),
    "vcruntime140.dll": (178616, "d1f4225df2cd877dbf130d5668a021dce3f94118455ff5ec952061c30afc9ce7"),
    "vcruntime140_1.dll": (50112, "a7146c08f89fe5b04541ab507cdb59ff7b44534d4ba3c668a426c6450a03434e"),
    "winsound.pyd": (31968, "be5394496d9ef633dc6d81d95c7816f0b0ffa3e90763af3aa41270fba0c16fe6"),
}


def _app_dir() -> Path | None:
    """The directory holding PersonAI.exe in a frozen build; None from source."""
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent


def bundled_runtime_dir() -> Path | None:
    """The shipped runtime directory, or None for a source checkout, another
    platform, or a build without it."""
    app = _app_dir()
    if app is None or os.name != "nt":
        return None
    path = app / "runtime" / DIRECTORY
    return path if path.is_dir() else None


def is_bundled(path: Path) -> bool:
    bundled = bundled_runtime_dir()
    try:
        return bundled is not None and Path(path).resolve() == bundled.resolve()
    except OSError:
        return False


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def compare(path: Path) -> str:
    """Why ``path`` is not exactly the pinned runtime, or '' if it is: the same
    file names, no folders or links, and every size and SHA-256 equal."""
    try:
        entries = sorted(Path(path).iterdir())
    except OSError as exc:
        return f"无法读取目录（{type(exc).__name__}）"
    found: dict[str, Path] = {}
    for entry in entries:
        if entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction()):
            return f"含有链接 {entry.name}"
        if not entry.is_file():
            return f"含有子目录 {entry.name}"
        found[entry.name] = entry
    missing = sorted(set(FILES) - set(found))
    if missing:
        return "缺少 " + "、".join(missing[:5])
    extra = sorted(set(found) - set(FILES))
    if extra:
        return "多出 " + "、".join(extra[:5])
    for name, (size, digest) in FILES.items():
        try:
            if found[name].stat().st_size != size:
                return f"{name} 大小不符"
            if _sha256(found[name]) != digest:
                return f"{name} 内容不符"
        except OSError as exc:
            return f"无法读取 {name}（{type(exc).__name__}）"
    return ""


_checked: dict[str, tuple] = {}
_checked_lock = threading.Lock()


def _stat_key(path: Path) -> tuple | None:
    try:
        return tuple((entry.name, entry.stat().st_size, entry.stat().st_mtime_ns)
                     for entry in sorted(Path(path).iterdir()))
    except OSError:
        return None


def check_bundled(path: Path) -> str:
    """compare(), remembered for this process. Every file is hashed the first
    time, and again whenever a file appears, disappears, or changes size or
    modification time. A plugin cannot change the runtime: it is granted read
    and execute only."""
    key = _stat_key(path)
    with _checked_lock:
        if key is not None and _checked.get(str(path)) == key:
            return ""
    reason = compare(path)
    if not reason and key is not None:
        with _checked_lock:
            _checked[str(path)] = key
    return reason
