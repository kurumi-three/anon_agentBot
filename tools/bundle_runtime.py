"""Put the pinned Python runtime into the Windows portable build (decision 0008).

    python tools/bundle_runtime.py dist/PersonAI

build_portable.ps1 runs this after PyInstaller. It reads the official embeddable
archive from build/vendor/python-runtime/ and never downloads it. It stops, and
leaves nothing in the build, when the archive is missing, its SHA-256 differs
from the pinned value, it holds an entry the pin does not list, or the unpacked
files do not match the pin. The development .venv is never read.
"""
from __future__ import annotations

import hashlib
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from personai.plugins import bundled_runtime as pin  # noqa: E402

VENDOR = ROOT / "build" / "vendor" / "python-runtime"

README = """PersonAI 受限插件运行时\r
\r
{directory} 是 Python {version} 官方 Windows embeddable package (64-bit)，未做改动。\r
来源：{url}\r
压缩包 SHA-256：{sha256}\r
许可证：{directory}\\LICENSE.txt\r
\r
只在 app-config.json 的 tools.pluginIsolation 设为 sandboxed 时使用。\r
不要改动或往其中添加文件：内容与发布清单不符时，受限插件会拒绝启动。\r
"""


class BundleError(Exception):
    pass


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def bundle(archive: Path, portable: Path) -> Path:
    """Unpack ``archive`` into ``portable/runtime/<version dir>``; return that dir."""
    if not archive.is_file():
        raise BundleError(
            f"Runtime archive not found: {archive}\n"
            f"Download {pin.SOURCE_URL}\n"
            f"and place it there (SHA-256 {pin.ARCHIVE_SHA256}). The build never downloads it.")
    digest = _sha256(archive)
    if digest != pin.ARCHIVE_SHA256:
        raise BundleError(f"Runtime archive SHA-256 mismatch: {digest}, expected {pin.ARCHIVE_SHA256}.")
    runtime_root = portable / "runtime"
    target = runtime_root / pin.DIRECTORY
    stage = runtime_root / (pin.DIRECTORY + ".partial")
    with zipfile.ZipFile(archive) as zf:
        infos = zf.infolist()
        names = [info.filename for info in infos]
        # Pinned names are plain file names, so this also rules out folders,
        # absolute paths and "..".
        unexpected = sorted(set(names) - set(pin.FILES))
        if unexpected or len(names) != len(set(names)) or set(names) != set(pin.FILES):
            raise BundleError(f"Runtime archive entries differ from the pin: unexpected {unexpected[:5]}, "
                              f"missing {sorted(set(pin.FILES) - set(names))[:5]}.")
        for info in infos:
            if info.file_size != pin.FILES[info.filename][0]:
                raise BundleError(f"Runtime archive entry {info.filename} has an unexpected size.")
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True)
        try:
            for info in infos:
                (stage / info.filename).write_bytes(zf.read(info))
            reason = pin.compare(stage)
            if reason:
                raise BundleError(f"Unpacked runtime differs from the pin: {reason}")
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)
            raise
    if target.exists():
        shutil.rmtree(target)
    stage.rename(target)
    (runtime_root / "README.txt").write_bytes(README.format(
        directory=pin.DIRECTORY, version=pin.VERSION, url=pin.SOURCE_URL,
        sha256=pin.ARCHIVE_SHA256).encode("utf-8"))
    return target


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    portable = Path(argv[1]).resolve()
    if not portable.is_dir():
        print(f"Portable directory not found: {portable}", file=sys.stderr)
        return 1
    try:
        target = bundle(VENDOR / pin.ARCHIVE, portable)
    except (BundleError, OSError, zipfile.BadZipFile) as exc:
        print(f"Plugin runtime not bundled: {exc}", file=sys.stderr)
        return 1
    size = sum(entry.stat().st_size for entry in target.iterdir())
    print(f"Plugin runtime: {target} ({len(pin.FILES)} files, {size / 1e6:.1f} MB, Python {pin.VERSION})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
