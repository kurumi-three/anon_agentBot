"""Git worktree 沙箱:自改代码全部发生在隔离检出里,主工作区零风险。

流程:create_sandbox(从 HEAD 建 worktree + 叠加未提交改动 + 固化基线 commit)
→ 外部编码 CLI 在里面改 → collect_diff(基线到现状的完整 patch)
→ dispose_sandbox(删 worktree 与分支)。patch 是唯一产物,应用与否归用户。

安全性质:
- 叠加只带「未跟踪且未被 gitignore」的文件 → .personai/ 密钥天然不进沙箱;
- 基线固化成 commit 在 selfedit/<id> 分支上,主分支与主工作区从不被写;
- 应用回主树前先 git apply --check,冲突时整体失败、一个文件都不动。
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..log import get_logger

_log = get_logger("selfedit.sandbox")

_GIT_TIMEOUT_S = 120


class SandboxError(RuntimeError):
    """git 操作失败(带 stderr 摘要)。"""


def _run_git(
    args: list[str],
    cwd: Path | str,
    *,
    timeout: int = _GIT_TIMEOUT_S,
    input_bytes: Optional[bytes] = None,
) -> bytes:
    """跑 git 子命令,非零退出抛 SandboxError。全程 bytes,patch 二进制安全。"""
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            input=input_bytes,
            capture_output=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise SandboxError("git 不可用:请确认已安装并在 PATH 里") from exc
    except subprocess.TimeoutExpired as exc:
        raise SandboxError(f"git {' '.join(args[:2])} 超时") from exc
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", "replace").strip()
        raise SandboxError(f"git {' '.join(args[:2])} 失败: {err[:400]}")
    return proc.stdout or b""


@dataclass
class Sandbox:
    repo_root: Path
    worktree: Path
    branch: str
    task_id: str


@dataclass
class DiffResult:
    patch: bytes
    stat: str
    files_changed: int
    insertions: int
    deletions: int

    @property
    def is_empty(self) -> bool:
        return not self.patch.strip()


def is_git_repo(repo_root: Path | str) -> bool:
    try:
        out = _run_git(["rev-parse", "--is-inside-work-tree"], repo_root)
    except SandboxError:
        return False
    return out.decode("utf-8", "replace").strip() == "true"


def create_sandbox(repo_root: Path | str, task_id: str) -> Sandbox:
    """从 HEAD 建 worktree 并叠加主工作区的未提交状态。"""
    root = Path(repo_root).resolve()
    if not is_git_repo(root):
        raise SandboxError(f"不是 git 仓库: {root}")
    worktree = root / ".personai" / "worktrees" / task_id
    if worktree.exists():
        raise SandboxError(f"worktree 目录已存在: {worktree}")
    branch = f"selfedit/{task_id}"
    _run_git(["worktree", "prune"], root)  # 顺手收走上次异常残留
    worktree.parent.mkdir(parents=True, exist_ok=True)
    _run_git(["worktree", "add", "-b", branch, str(worktree), "HEAD"], root)
    sandbox = Sandbox(repo_root=root, worktree=worktree, branch=branch, task_id=task_id)
    try:
        _overlay_uncommitted(sandbox)
    except Exception:
        dispose_sandbox(sandbox)
        raise
    return sandbox


def _overlay_uncommitted(sandbox: Sandbox) -> None:
    """把主工作区未提交状态复刻进 worktree,然后固化成基线 commit。

    固化后 worktree 里的任何 diff 都恰好是编码 CLI 的改动,不混入用户已有改动。
    """
    repo, wt = sandbox.repo_root, sandbox.worktree
    # 1) 已跟踪文件的未提交改动(staged + unstaged 的合并视图)
    patch = _run_git(["diff", "HEAD", "--binary"], repo)
    if patch.strip():
        _run_git(["apply", "--whitespace=nowarn", "-"], wt, input_bytes=patch)
    # 2) 未跟踪且未被 ignore 的文件。.personai/ 双保险跳过:
    #    即便用户改了 .gitignore,密钥/运行时数据/嵌套 worktree 也绝不进沙箱
    listing = _run_git(["ls-files", "--others", "--exclude-standard", "-z"], repo)
    for rel in listing.decode("utf-8", "replace").split("\0"):
        if not rel or rel.startswith(".personai/"):
            continue
        src = repo / rel
        if not src.is_file():
            continue
        dst = wt / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    # 3) 固化基线(分支只存在于 selfedit/<id>,主分支不动)
    _run_git(["add", "-A"], wt)
    _run_git(
        [
            "-c", "user.name=personai-selfedit",
            "-c", "user.email=selfedit@personai.local",
            "commit", "--no-verify", "--allow-empty", "-m",
            "selfedit: baseline overlay",
        ],
        wt,
    )


def collect_diff(sandbox: Sandbox) -> DiffResult:
    """收集编码 CLI 在 worktree 里做的全部改动(相对基线 commit)。"""
    wt = sandbox.worktree
    _run_git(["add", "-A"], wt)  # 新增/删除文件也进 diff 视野
    patch = _run_git(["diff", "--cached", "--binary"], wt)
    stat = _run_git(["diff", "--cached", "--stat"], wt).decode("utf-8", "replace").strip()
    files = ins = dels = 0
    numstat = _run_git(["diff", "--cached", "--numstat"], wt).decode("utf-8", "replace")
    for line in numstat.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        files += 1
        try:
            ins += int(parts[0])
            dels += int(parts[1])
        except ValueError:
            pass  # 二进制文件 numstat 显示 "-"
    return DiffResult(patch=patch, stat=stat, files_changed=files, insertions=ins, deletions=dels)


def dispose_sandbox(sandbox: Sandbox) -> None:
    """尽力清理 worktree 与分支;失败只记日志(残留可被下次 prune 收走)。"""
    repo = sandbox.repo_root
    try:
        _run_git(["worktree", "remove", "--force", str(sandbox.worktree)], repo)
    except SandboxError as exc:
        _log.warning("worktree remove 失败,退回 rmtree: %s", exc)
        shutil.rmtree(sandbox.worktree, ignore_errors=True)
        try:
            _run_git(["worktree", "prune"], repo)
        except SandboxError:
            pass
    try:
        _run_git(["branch", "-D", sandbox.branch], repo)
    except SandboxError as exc:
        _log.warning("删除分支 %s 失败: %s", sandbox.branch, exc)


def apply_patch_to_repo(repo_root: Path | str, patch: bytes) -> None:
    """把用户批准的 patch 打回主工作区。

    先 --check 干跑:任何一个文件冲突都整体失败,不落任何改动。
    """
    if not patch.strip():
        return
    root = Path(repo_root).resolve()
    _run_git(["apply", "--check", "--whitespace=nowarn", "-"], root, input_bytes=patch)
    _run_git(["apply", "--whitespace=nowarn", "-"], root, input_bytes=patch)
