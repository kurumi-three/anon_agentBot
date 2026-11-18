"""Decision 0022: tools and official plugins reach the system only through
``personai.platform_adapter``.

Scans ``personai/tools`` and ``plugins`` for direct system access: imports of
process, native, desktop and network modules, and file-writing calls. Any
finding fails the check. ``FROZEN`` held the debt from before the adapter
layer; the migration emptied it (2026-11-18), and it must stay empty: new
system access belongs in an adapter, not in a tool or plugin.

    python tools/system_access.py          # check
    python tools/system_access.py --list   # print every finding
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCANNED = (ROOT / "personai" / "tools", ROOT / "plugins")

# Modules that act on the system directly. Read-only helpers such as pathlib
# stay allowed; ``os`` is checked by call (walk, replace, remove ...).
SYSTEM_MODULES = frozenset({
    "subprocess", "ctypes", "msvcrt", "winreg", "socket", "tempfile", "shutil",
    "win32api", "win32con", "win32gui", "win32process", "win32ui", "pywintypes",
    "httpx", "requests", "urllib.request", "mss", "pyautogui", "psutil",
})
OS_CALLS = frozenset({"walk", "scandir", "listdir", "replace", "remove", "unlink", "rename", "makedirs",
                      "mkdir", "rmdir", "system", "startfile", "fdopen", "chmod", "popen"})
PATH_WRITES = frozenset({"write_text", "write_bytes", "unlink", "rmdir", "mkdir", "touch"})

# module (posix path from the repo root) -> findings allowed for now.
FROZEN: dict[str, frozenset[str]] = {}


def findings(path: Path) -> set[str]:
    tree = ast.parse(path.read_text("utf-8"), str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in SYSTEM_MODULES or alias.name.split(".")[0] in (SYSTEM_MODULES - {"urllib.request"}):
                    found.add("import " + alias.name)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module in SYSTEM_MODULES or node.module.split(".")[0] in (SYSTEM_MODULES - {"urllib.request"}):
                found.add("import " + node.module)
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "open":
                found.add("open()")
            elif isinstance(func, ast.Attribute):
                if isinstance(func.value, ast.Name) and func.value.id == "os" and func.attr in OS_CALLS:
                    found.add(f"os.{func.attr}()")
                elif func.attr in PATH_WRITES:
                    found.add(f".{func.attr}()")
    return found


def scan() -> dict[str, set[str]]:
    result = {}
    for base in SCANNED:
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            found = findings(path)
            if found:
                result[path.relative_to(ROOT).as_posix()] = found
    return result


def main(argv: list[str]) -> int:
    current = scan()
    if "--list" in argv:
        for module, found in current.items():
            print(f"{module}: {', '.join(sorted(found))}")
        return 0
    new = {m: sorted(f - FROZEN.get(m, frozenset())) for m, f in current.items()}
    new = {m: f for m, f in new.items() if f}
    stale = {m: sorted(FROZEN[m] - current.get(m, set())) for m in FROZEN}
    stale = {m: f for m, f in stale.items() if f}
    for module, found in new.items():
        print(f"{module}: direct system access {', '.join(found)}; go through personai.platform_adapter (0022)")
    for module, found in stale.items():
        print(f"{module}: {', '.join(found)} is gone; remove it from FROZEN in tools/system_access.py")
    if new or stale:
        return 1
    debt = sum(len(f) for f in FROZEN.values())
    print(f"tools and plugins reach the system only through the adapters ({debt} frozen exceptions left)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
