"""自改代码服务:发起提案(worktree + CLI + diff)与用户批准后的应用。

propose_code_change 永不改主工作区:所有编辑发生在沙箱,产物只有 patch。
apply_change / reject_change 只由用户入口(终端/设置页)调用,不暴露给模型。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Optional

from ..config import get_app_root
from ..log import get_logger
from ..tools.policy import SelfEditConfig, load_selfedit_config
from . import store
from .runner import RunnerResult, run_coding_cli
from .sandbox import (
    SandboxError,
    apply_patch_to_repo,
    collect_diff,
    create_sandbox,
    dispose_sandbox,
    is_git_repo,
)

_log = get_logger("selfedit.service")

RunnerFn = Callable[..., RunnerResult]


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def propose_code_change(
    task: str,
    *,
    config: Optional[SelfEditConfig] = None,
    repo_root: Optional[Path | str] = None,
    runner: Optional[RunnerFn] = None,
) -> dict[str, Any]:
    """跑完整提案管线,返回记录 dict(status: pending/empty/failed)。不抛异常。"""
    cfg = config or load_selfedit_config()
    task = str(task or "").strip()
    task_id = store.new_task_id()
    record: dict[str, Any] = {
        "id": task_id,
        "task": task,
        "status": store.STATUS_FAILED,
        "summary": "",
        "error": "",
        "stat": "",
        "filesChanged": 0,
        "insertions": 0,
        "deletions": 0,
        "createdAt": _now_iso(),
        "finishedAt": "",
    }
    sandbox = None
    try:
        if not cfg.enabled:
            record["error"] = "自改代码功能未开启(tools.selfEdit.enabled)"
            return record
        if not task:
            record["error"] = "任务描述为空"
            return record
        root = Path(repo_root) if repo_root else get_app_root()
        if not is_git_repo(root):
            record["error"] = f"项目不是 git 仓库: {root}"
            return record

        run = runner or run_coding_cli
        sandbox = create_sandbox(root, task_id)
        result = run(sandbox.worktree, task, cli_path=cfg.cli_path, timeout_s=cfg.timeout_seconds)
        record["summary"] = result.summary
        if not result.ok:
            record["error"] = result.error or "编码 CLI 执行失败"
            return record

        diff = collect_diff(sandbox)
        if diff.is_empty:
            record["status"] = store.STATUS_EMPTY
            return record
        if len(diff.patch) > cfg.max_diff_bytes:
            record["error"] = f"改动过大({len(diff.patch)} 字节),已丢弃;请拆小任务"
            return record

        store.patch_path(task_id).write_bytes(diff.patch)
        record.update(
            status=store.STATUS_PENDING,
            stat=diff.stat,
            filesChanged=diff.files_changed,
            insertions=diff.insertions,
            deletions=diff.deletions,
        )
        return record
    except SandboxError as exc:
        record["error"] = str(exc)
        return record
    except Exception as exc:  # noqa: BLE001 — 管线失败不能炸掉调用方(工具环)
        _log.warning("selfedit propose 异常", exc_info=True)
        record["error"] = f"{type(exc).__name__}: {exc}"
        return record
    finally:
        record["finishedAt"] = _now_iso()
        try:
            store.save_record(record)
        except Exception:  # noqa: BLE001
            _log.warning("selfedit 记录保存失败 id=%s", task_id, exc_info=True)
        if sandbox is not None:
            dispose_sandbox(sandbox)


def apply_change(task_id: str, *, repo_root: Optional[Path | str] = None) -> dict[str, Any]:
    """用户批准:把 pending 的 patch 打回主工作区(冲突则整体失败)。"""
    record = store.load_record(task_id)
    if record is None:
        raise ValueError(f"找不到改动记录: {task_id}")
    if record.get("status") != store.STATUS_PENDING:
        raise ValueError(f"改动 {task_id} 状态是 {record.get('status')},不能应用")
    patch = store.patch_path(task_id).read_bytes()
    root = Path(repo_root) if repo_root else get_app_root()
    apply_patch_to_repo(root, patch)
    record["status"] = store.STATUS_APPLIED
    record["appliedAt"] = _now_iso()
    store.save_record(record)
    return record


def reject_change(task_id: str) -> dict[str, Any]:
    record = store.load_record(task_id)
    if record is None:
        raise ValueError(f"找不到改动记录: {task_id}")
    if record.get("status") != store.STATUS_PENDING:
        raise ValueError(f"改动 {task_id} 状态是 {record.get('status')},不能拒绝")
    record["status"] = store.STATUS_REJECTED
    record["rejectedAt"] = _now_iso()
    store.save_record(record)
    return record
