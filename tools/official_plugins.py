"""Generate or check the official plugin catalog, and build the packages (decision 0014).

The catalog, personai/plugins/official-plugins.json, ships with the app and is
what the loader checks installed packages against: entry point, exact file
set and every file's SHA-256. It is generated from the source tree under
plugins/ and committed, so a release and the code it carries always agree.

Each official package is a zip laid out exactly like its installed
directory: ``plugin.json`` and the plugin's ``.py`` files at the root, no
wrapping folder, so installing is unpacking with no path rewriting.

    python tools/official_plugins.py            # rewrite the catalog
    python tools/official_plugins.py --check    # exit 1 if it is out of date
    python tools/official_plugins.py --package OUT [--features qq,automation]
        # write the package zips and the release catalog into OUT; with
        # --features, list only plugins whose required modules that build has
"""
from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from personai.plugins.official import file_digest, normalized  # noqa: E402  (same digest as the loader)
CATALOG = ROOT / "personai" / "plugins" / "official-plugins.json"
VERSION = "0.3.0"  # the app version; official packages are pinned to it
# A fixed timestamp keeps the zips byte-for-byte reproducible.
ZIP_DATE = (2026, 1, 1, 0, 0, 0)

# id, import name (= source directory), title, entry point, modules the plugin
# imports from outside the standard library, build feature that provides them
PLUGINS = (
    ("builtin.qq", "qq", "QQ 连接", "plugin:QQPlugin", ("websockets", "PIL"), "qq"),
    # win32ui is not listed: Gal uses it only for the optional PrintWindow
    # capture, inside try/except, and falls back to mss without it.
    ("builtin.gal", "gal", "Gal 陪玩", "plugin:GalPlugin",
     ("mss", "PIL", "rapidocr", "onnxruntime", "win32gui", "win32api", "win32process"), "automation"),
)


def files_of(directory: Path) -> dict[str, str]:
    files = {}
    for path in sorted(directory.rglob("*.py")):
        relative = path.relative_to(directory)
        if "__pycache__" in relative.parts:
            continue
        files[relative.as_posix()] = file_digest(path.read_bytes())
    return files


def build() -> dict:
    plugins = []
    for plugin_id, name, title, entry, requires, _feature in PLUGINS:
        directory = ROOT / "plugins" / name
        files = files_of(directory)
        if not files:
            raise SystemExit(f"no source for {plugin_id} in {directory}")
        plugins.append({"id": plugin_id, "name": name, "title": title, "version": VERSION,
                        "entry": entry, "requires": list(requires), "files": files})
    return {"schemaVersion": 1, "plugins": plugins}


def render(catalog: dict) -> str:
    return json.dumps(catalog, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


def package_manifest(item: dict) -> dict:
    """The package's own plugin.json: display metadata that must agree with the
    catalog (the loader refuses a package whose plugin.json disagrees)."""
    return {"id": item["id"], "name": item["name"], "title": item["title"], "version": item["version"],
            "entry": item["entry"]}


def archive_name(item: dict) -> str:
    return f"personai-plugin-{item['name']}-{item['version']}.zip"


def write_archive(item: dict, path: Path) -> str:
    """Write one package zip, flat and identical to the installed directory;
    returns its SHA-256. Files are stored with LF line endings, the bytes the
    catalog digests cover, in sorted order with a fixed timestamp."""
    source = ROOT / "plugins" / item["name"]
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        def add(name: str, data: bytes) -> None:
            info = zipfile.ZipInfo(name, ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, data)
        add("plugin.json", (json.dumps(package_manifest(item), ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        for rel in sorted(item["files"]):
            data = normalized((source / rel).read_bytes())
            if hashlib.sha256(data).hexdigest() != item["files"][rel]:
                raise SystemExit(f"{item['id']}: {rel} differs from the catalog; run python tools/official_plugins.py")
            add(rel, data)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def selected(features: set[str] | None) -> list[dict]:
    """Catalog entries a build with these features can run: every required
    module must be provided by a selected feature. None means all."""
    by_id = {plugin_id: feature for plugin_id, *_rest, feature in PLUGINS}
    items = build()["plugins"]
    if features is None:
        return items
    return [item for item in items if by_id[item["id"]] in features]


def package(out: Path, features: set[str] | None) -> dict:
    """Write the zips and the release catalog (the source catalog plus each
    package's archive name and SHA-256) into ``out``."""
    out.mkdir(parents=True, exist_ok=True)
    plugins = []
    for item in selected(features):
        name = archive_name(item)
        digest = write_archive(item, out / name)
        plugins.append({**item, "archive": name, "sha256": digest})
    catalog = {"schemaVersion": 1, "plugins": plugins}
    (out / CATALOG.name).write_text(render(catalog), encoding="utf-8", newline="\n")
    return catalog


def _features(argv: list[str]) -> set[str] | None:
    if "--features" not in argv:
        return None
    value = argv[argv.index("--features") + 1]
    return {part.strip().lower() for part in value.split(",") if part.strip()}


def main() -> int:
    argv = sys.argv[1:]
    if "--package" in argv:
        out = Path(argv[argv.index("--package") + 1])
        catalog = package(out, _features(argv))
        listed = ", ".join(f"{p['id']} ({p['archive']})" for p in catalog["plugins"]) or "none"
        print(f"wrote {len(catalog['plugins'])} package(s) to {out}: {listed}")
        return 0
    text = render(build())
    if "--check" in argv:
        current = CATALOG.read_text(encoding="utf-8") if CATALOG.is_file() else ""
        if current.replace("\r\n", "\n") != text:
            print("official-plugins.json is out of date; run python tools/official_plugins.py")
            return 1
        print("official-plugins.json is up to date")
        return 0
    CATALOG.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {CATALOG.relative_to(ROOT)} ({sum(len(p['files']) for p in build()['plugins'])} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
