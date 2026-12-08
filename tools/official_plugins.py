"""Generate or check the official plugin catalog, and build the packages (decision 0014).

The catalog, personai/plugins/official-plugins.json, ships with the app and is
what the loader checks installed packages against: entry point, exact file
set and every file's SHA-256. It is generated from the source tree under
plugins/ and committed, so a release and the code it carries always agree.

Each official package is a zip laid out exactly like its installed
directory: ``plugin.json`` and the plugin's ``.py`` files at the root, no
wrapping folder, so installing is unpacking with no path rewriting. Files are
stored uncompressed with LF line endings, in sorted order, with fixed
metadata, so the same source gives the same zip on any machine; the catalog
records that zip's SHA-256, which an install checks first.

    python tools/official_plugins.py            # rewrite the catalog
    python tools/official_plugins.py --check    # exit 1 if it is out of date
    python tools/official_plugins.py --package OUT [--features qq,automation]
        # write the package zips and the catalog into OUT; with --features,
        # list only plugins whose required modules that build packages
"""
from __future__ import annotations

import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from personai.plugins.official import archive_name, file_digest, load_catalog, normalized  # noqa: E402  (same rules as the loader)
CATALOG = ROOT / "personai" / "plugins" / "official-plugins.json"
VERSION = "0.3.0"  # the app version; official packages are pinned to it
# Fixed metadata keeps the zips byte-for-byte reproducible across machines.
ZIP_DATE = (2026, 1, 1, 0, 0, 0)

# id, import name (= source directory), title, entry point, modules the plugin
# imports from outside the standard library, build feature that provides them,
# data paths it owns under the data directory (kept on uninstall, removed only
# by "delete data"), the upgrade auto-install rule, conversation channels it
# provides. Auto-install rules, decided once per plugin when its package ships
# with the app: "if-data" installs it when any of its data paths exists (the
# user used it before); "unless-disabled" installs it unless
# plugins.<name>.enabled is false in app-config.
PLUGINS = (
    ("builtin.qq", "qq", "QQ 连接", "plugin:QQPlugin", ("websockets", "PIL"), "qq",
     ("qq-channel.json", "qq-channel.db", "qq-channel.db-journal", "media/emoji"), "if-data", ("qq",)),
    # win32ui is not listed: Gal uses it only for the optional PrintWindow
    # capture, inside try/except, and falls back to mss without it.
    ("builtin.gal", "gal", "游戏陪玩", "plugin:GalPlugin",
     ("mss", "PIL", "rapidocr", "onnxruntime", "win32gui", "win32api", "win32process"), "automation",
     (), "unless-disabled", ()),
    ("builtin.bilibili", "bilibili", "B站深度互动", "plugin:BilibiliPlugin",
     (), "web", ("memory/bili-actions.jsonl",), "unless-disabled", ()),
    ("builtin.study", "study", "学习资料库", "plugin:StudyPlugin",
     (), "study", (), "unless-disabled", ()),
)


def files_of(directory: Path) -> dict[str, str]:
    files = {}
    for path in sorted(directory.rglob("*.py")):
        relative = path.relative_to(directory)
        if "__pycache__" in relative.parts:
            continue
        files[relative.as_posix()] = file_digest(path.read_bytes())
    return files


def package_manifest(item: dict) -> dict:
    """The package's own plugin.json: display metadata that must agree with the
    catalog (the loader refuses a package whose plugin.json disagrees)."""
    return {"id": item["id"], "name": item["name"], "title": item["title"], "version": item["version"],
            "entry": item["entry"]}


def archive_bytes(item: dict) -> bytes:
    """One package zip, flat and identical to the installed directory. Stored
    (uncompressed), LF line endings (the bytes the file digests cover), sorted
    names, fixed timestamp and attributes: the same source gives the same
    bytes on any machine."""
    source = ROOT / "plugins" / item["name"]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        def add(name: str, data: bytes) -> None:
            info = zipfile.ZipInfo(name, ZIP_DATE)
            info.compress_type = zipfile.ZIP_STORED
            info.create_system = 0
            info.external_attr = 0o644 << 16
            archive.writestr(info, data)
        add("plugin.json", (json.dumps(package_manifest(item), ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        for rel in sorted(item["files"]):
            try:
                data = normalized((source / rel).read_bytes())
            except FileNotFoundError:
                raise SystemExit(f"{item['id']}: missing catalog file: {rel}") from None
            if hashlib.sha256(data).hexdigest() != item["files"][rel]:
                raise SystemExit(f"{item['id']}: {rel} differs from its recorded SHA-256")
            add(rel, data)
    return buffer.getvalue()


def build() -> dict:
    plugins = []
    for plugin_id, name, title, entry, requires, _feature, data, auto_install, channels in PLUGINS:
        directory = ROOT / "plugins" / name
        files = files_of(directory)
        if not files:
            raise SystemExit(f"no source for {plugin_id} in {directory}")
        item = {"id": plugin_id, "name": name, "title": title, "version": VERSION, "entry": entry,
                "requires": list(requires), "data": list(data), "autoInstall": auto_install,
                "channels": list(channels), "files": files}
        item["archive"] = archive_name(name, VERSION)
        item["sha256"] = hashlib.sha256(archive_bytes(item)).hexdigest()
        plugins.append(item)
    return {"schemaVersion": 1, "plugins": plugins}


def render(catalog: dict) -> str:
    return json.dumps(catalog, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


def selected(features: set[str] | None) -> list[dict]:
    """Catalog entries a build with these features can run: every required
    module must be provided by a selected feature. None means all."""
    # Overlay upgrades can leave retired .py files beside the current sources.
    # Only the release catalog defines the file set and digest for a package.
    entries = load_catalog(CATALOG)
    if set(entries) != {row[0] for row in PLUGINS}:
        raise SystemExit("missing or invalid release catalog: " + str(CATALOG))
    for plugin_id, name, *_ in PLUGINS:
        entry = entries[plugin_id]
        if entry.name != name or entry.version != VERSION:
            raise SystemExit(f"{plugin_id}: release catalog name or version mismatch")
    by_id = {row[0]: row[5] for row in PLUGINS}
    items = json.loads(CATALOG.read_text(encoding="utf-8"))["plugins"]
    return [item for item in items if features is None or by_id[item["id"]] in features]


def package(out: Path, features: set[str] | None) -> dict:
    """Write the zips and the catalog filtered to them into ``out``. Entries
    are the source catalog's, unchanged."""
    out.mkdir(parents=True, exist_ok=True)
    items = selected(features)
    for item in items:
        data = archive_bytes(item)
        if hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise SystemExit(f"{item['id']}: package differs from the catalog")
        (out / item["archive"]).write_bytes(data)
    catalog = {"schemaVersion": 1, "plugins": items}
    (out / CATALOG.name).write_text(render(catalog), encoding="utf-8", newline="\n")
    return catalog


def _features(argv: list[str]) -> set[str] | None:
    if "--features" not in argv:
        return None
    value = argv[argv.index("--features") + 1]
    return {part.strip().lower() for part in value.split(",") if part.strip()}


def main() -> int:
    argv = sys.argv[1:]
    if argv == ["--verify-bundled"]:
        import os
        import tempfile
        from personai.plugins.official_install import install_bundled

        with tempfile.TemporaryDirectory() as scratch:
            os.environ["PERSONAI_DATA_DIR"] = scratch
            catalog = load_catalog()
            if not catalog or "builtin.qq" not in catalog:
                raise SystemExit("QQ missing from bundled server catalog")
            for plugin_id in catalog:
                install_bundled(plugin_id)
        return 0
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
