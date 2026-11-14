"""Generate or check the official plugin catalog (decision 0014).

The catalog, personai/plugins/official-plugins.json, ships with the app and is
what the loader checks installed packages against: entry point, exact file
set and every file's SHA-256. It is generated from the source tree under
plugins/ and committed, so a release and the code it carries always agree.

    python tools/official_plugins.py          # rewrite the catalog
    python tools/official_plugins.py --check  # exit 1 if it is out of date
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from personai.plugins.official import file_digest  # noqa: E402  (same digest as the loader)
CATALOG = ROOT / "personai" / "plugins" / "official-plugins.json"
VERSION = "0.3.0"  # the app version; official packages are pinned to it

# id, import name (= source directory), title, entry point, modules the build must include
PLUGINS = (
    ("builtin.qq", "qq", "QQ 连接", "plugin:QQPlugin", ("websockets", "PIL")),
    ("builtin.gal", "gal", "Gal 陪玩", "plugin:GalPlugin",
 ("mss", "PIL", "rapidocr", "onnxruntime", "win32gui", "win32api", "win32ui")),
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
    for plugin_id, name, title, entry, requires in PLUGINS:
        directory = ROOT / "plugins" / name
        files = files_of(directory)
        if not files:
            raise SystemExit(f"no source for {plugin_id} in {directory}")
        plugins.append({"id": plugin_id, "name": name, "title": title, "version": VERSION,
                        "entry": entry, "requires": list(requires), "files": files})
    return {"schemaVersion": 1, "plugins": plugins}


def render(catalog: dict) -> str:
    return json.dumps(catalog, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


def main() -> int:
    text = render(build())
    if "--check" in sys.argv:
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
