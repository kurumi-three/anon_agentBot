"""终端审查入口:python -m personai.selfedit [list|show <id>|apply <id>|reject <id>]"""
from __future__ import annotations

import sys
from typing import Any

from . import store
from .service import apply_change, reject_change


def _print_record(r: dict[str, Any], verbose: bool = False) -> None:
    print(f"[{str(r.get('status', '?')):8}] {r.get('id')}  {r.get('createdAt', '')}")
    print(f"  任务: {str(r.get('task', ''))[:120]}")
    if r.get("stat"):
        print("  " + "\n  ".join(str(r["stat"]).splitlines()))
    if r.get("error"):
        print(f"  错误: {r['error']}")
    if verbose and r.get("summary"):
        print(f"  代理说明: {r['summary']}")


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "list"
    if cmd == "list":
        records = store.list_records()
        if not records:
            print("没有改动记录")
            return 0
        for r in records:
            _print_record(r)
        return 0
    if cmd in ("show", "apply", "reject"):
        if len(argv) < 2:
            print(f"用法: python -m personai.selfedit {cmd} <id>")
            return 2
        task_id = argv[1]
        if cmd == "show":
            r = store.load_record(task_id)
            if r is None:
                print(f"找不到: {task_id}")
                return 1
            _print_record(r, verbose=True)
            try:
                patch = store.patch_path(task_id)
            except ValueError as exc:
                print(f"失败: {exc}")
                return 1
            if patch.exists():
                print("\n--- patch ---")
                print(patch.read_text("utf-8", errors="replace"))
            return 0
        try:
            if cmd == "apply":
                apply_change(task_id)
                print(f"已应用 {task_id};重启应用后生效")
            else:
                reject_change(task_id)
                print(f"已拒绝 {task_id}")
            return 0
        except Exception as exc:  # noqa: BLE001 — 终端入口,人类可读即可
            print(f"失败: {exc}")
            return 1
    print("用法: python -m personai.selfedit [list|show <id>|apply <id>|reject <id>]")
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
