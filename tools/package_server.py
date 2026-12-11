"""Build the server update as personai-server.tar.gz beside the project directory."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import tarfile
import tempfile
from pathlib import Path

from official_plugins import ROOT, archive_bytes, selected


def add_file(tar, name, data):
    if name.endswith(".sh"):
        data = data.replace(b"\r\n", b"\n")
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = 0o644
    tar.addfile(info, io.BytesIO(data))


def runtime_files():
    yield from (ROOT / name for name in (
        "Dockerfile", ".dockerignore", "pyproject.toml", "README.md", "main.py",
        "tools/official_plugins.py", "tools/update_server.sh",
        "examples/plugins/task-status/plugin.json", "examples/plugins/task-status/server.py",
        "ui/admin.html", "ui/index.html", "ui/pet.html", "ui/package.json", "ui/package-lock.json",
        "ui/tsconfig.json", "ui/tsconfig.node.json", "ui/vite.config.ts",
    ))
    for directory in ("personai", "roles", "ui/src", "ui/public"):
        for path in sorted((ROOT / directory).rglob("*")):
            if (path.is_file() and not any(p.startswith(".") or p == "__pycache__" for p in path.relative_to(ROOT).parts)
                    and path.suffix not in {".pyc", ".pyo", ".log"} and ".test." not in path.name and ".spec." not in path.name):
                yield path


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description="Build personai-server.tar.gz for Docker deployment.")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output .tar.gz path (default: ../personai-server.tar.gz beside the repo).",
    )
    args = parser.parse_args(argv)
    target = args.output.resolve() if args.output is not None else ROOT.parent / "personai-server.tar.gz"
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
        pending = Path(scratch) / target.name
        with pending.open("wb") as output, gzip.GzipFile(filename="", fileobj=output, mode="wb", mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w|") as tar:
                for path in runtime_files():
                    add_file(tar, path.relative_to(ROOT).as_posix(), path.read_bytes())
                for entry in selected(None):
                    bundle = archive_bytes(entry)
                    if hashlib.sha256(bundle).hexdigest() != entry["sha256"]:
                        raise ValueError(f"{entry['id']} differs from the release catalog")
                    add_file(tar, "plugins/bundled/" + entry["archive"], bundle)
                    for name in sorted(entry["files"]):
                        path = ROOT / "plugins" / entry["name"] / name
                        add_file(tar, path.relative_to(ROOT).as_posix(), path.read_bytes())
        pending.replace(target)
    print(target, hashlib.sha256(target.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
