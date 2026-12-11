"""Static checks before committing: lint, layer contracts and the import cycle.

    uv run --locked --only-group lint tools/check.py

Each check only blocks new problems. Existing debt is recorded in pyproject.toml
(import-linter ignore lists) and below (cycle ceiling); lower the numbers when a
change removes debt, never raise them.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]

# Size of the largest strongly connected import component, counting imports
# inside functions. 79 of 249 modules before C2, then 31, then 22 (2026-11-06),
# then 15 (C4, 2026-11-07), then 13 and 10 (ADR 0030), then 9 (ADR 0031).
# Lower the ceiling as cycles break.
MAX_CYCLE_MODULES = 9


def run(title: str, command: list[str]) -> bool:
    print(f"== {title}", flush=True)
    env = {**os.environ, "PYTHONUTF8": "1"}
    return subprocess.run(command, cwd=ROOT, env=env).returncode == 0


def largest_cycle() -> list[str]:
    """Largest group of modules that all reach each other through imports."""
    import grimp

    sys.path.insert(0, str(ROOT))
    graph = grimp.build_graph("personai", cache_dir=None)
    edges = {m: sorted(graph.find_modules_directly_imported_by(m)) for m in graph.modules}
    # Iterative Tarjan: recursion would overflow on long import chains.
    index, low, on_stack, stack, best = {}, {}, set(), [], []
    counter = 0
    for start in sorted(edges):
        if start in index:
            continue
        work = [(start, 0)]
        while work:
            node, i = work.pop()
            if i == 0:
                index[node] = low[node] = counter
                counter += 1
                stack.append(node)
                on_stack.add(node)
            targets = edges.get(node, [])
            if i < len(targets):
                work.append((node, i + 1))
                target = targets[i]
                if target not in index:
                    work.append((target, 0))
                elif target in on_stack:
                    low[node] = min(low[node], index[target])
                continue
            if low[node] == index[node]:
                component = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                if len(component) > len(best):
                    best = component
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
    return sorted(best)


def main() -> int:
    ok = run("ruff", [sys.executable, "-m", "ruff", "check", "personai", "plugins", "main.py", "tools"])
    # importlinter.cli has no __main__ guard; `-m` would import it and exit 0 unchecked.
    ok = run("import-linter", [sys.executable, "-c",
                               "import sys; from importlinter.cli import lint_imports_command as c; "
                               "sys.exit(c(prog_name='lint-imports'))"]) and ok
    print("== official plugin catalog", flush=True)
    ok = run("official-plugins", [sys.executable, str(ROOT / "tools" / "official_plugins.py"), "--check"]) and ok
    ok = run("model-prices", [sys.executable, str(ROOT / "tools" / "model_prices.py"), "--check"]) and ok
    # Decision 0022: tools and plugins reach the system only through the adapters.
    ok = run("system access", [sys.executable, str(ROOT / "tools" / "system_access.py")]) and ok
    print("== import cycle", flush=True)
    cycle = largest_cycle()
    print(f"largest cycle: {len(cycle)} modules (ceiling {MAX_CYCLE_MODULES})")
    if len(cycle) > MAX_CYCLE_MODULES:
        print("The cycle grew. New import paths that close a loop include:")
        print("  " + ", ".join(m.removeprefix("personai.") for m in cycle))
        ok = False
    elif len(cycle) < MAX_CYCLE_MODULES:
        print(f"Cycle shrank; lower MAX_CYCLE_MODULES in tools/check.py to {len(cycle)}.")
    print("all checks passed" if ok else "checks failed")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
