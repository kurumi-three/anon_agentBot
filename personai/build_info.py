"""运行中的到底是哪一份代码。

反复出现过这样的死循环:改完、提交、让用户重启,用户说「还是不行」,
而实际上他跑的是没重启的旧进程、或另一条路径下的旧副本。日志里没有
任何东西能区分这两种情况,于是每一轮都要重新猜。

启动时打一行版本指纹就能一劳永逸:提交号 + 源码目录 + 关键文件的修改时间。
用户贴日志时,第一行就说明白了跑的是哪份代码。
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path


def _git_describe(root: Path) -> str:
    """取当前提交号;不是 git 仓库或没有 git 命令时返回空串。"""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if out.returncode != 0:
            return ""
        commit = (out.stdout or "").strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        changed = bool((dirty.stdout or "").strip())
        return f"{commit}{'+改动' if changed else ''}"
    except Exception:  # noqa: BLE001 — 取不到版本绝不能挡住启动
        return ""


def build_fingerprint() -> str:
    """一行版本指纹,给启动日志用。"""
    frozen = bool(getattr(sys, "frozen", False))
    try:
        root = Path(__file__).resolve().parent.parent
    except Exception:  # noqa: BLE001
        return "版本未知"

    parts: list[str] = []
    if frozen:
        parts.append("打包版")
    commit = _git_describe(root)
    if commit:
        parts.append(f"提交 {commit}")

    # 关键源文件的修改时间:即使不是 git 仓库,也能看出跑的是不是新代码
    newest = 0.0
    for name in ("personai/desktop/pet_window.py", "personai/desktop/live2d_pet.py", "personai/app.py"):
        try:
            newest = max(newest, (root / name).stat().st_mtime)
        except OSError:
            continue
    if newest:
        stamp = datetime.fromtimestamp(newest).strftime("%m-%d %H:%M")
        parts.append(f"源码最后修改 {stamp}")

    parts.append(f"pid {os.getpid()}")
    parts.append(f"运行目录 {root}")
    return " | ".join(parts) if parts else "版本未知"
