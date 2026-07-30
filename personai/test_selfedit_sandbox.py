from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from personai.selfedit.sandbox import (
    SandboxError,
    apply_patch_to_repo,
    collect_diff,
    create_sandbox,
    dispose_sandbox,
    is_git_repo,
)


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t.local", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
    )


class SelfEditSandboxTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.repo = Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        _git(["init", "-q"], self.repo)
        (self.repo / ".gitignore").write_text(".personai/*\n", encoding="utf-8")
        (self.repo / "a.txt").write_text("v1\n", encoding="utf-8")
        _git(["add", "-A"], self.repo)
        _git(["commit", "-q", "-m", "init"], self.repo)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_not_a_repo(self) -> None:
        other = Path(self._tmp.name) / "plain"
        other.mkdir()
        self.assertFalse(is_git_repo(other))
        with self.assertRaises(SandboxError):
            create_sandbox(other, "x1")

    def test_overlay_diff_apply_dispose(self) -> None:
        # 主工作区未提交状态:改已跟踪文件 + 加未跟踪文件 + .personai"密钥"
        (self.repo / "a.txt").write_text("v2\n", encoding="utf-8")
        (self.repo / "b.txt").write_text("new\n", encoding="utf-8")
        secret_dir = self.repo / ".personai"
        secret_dir.mkdir()
        (secret_dir / "model-providers.json").write_text("[]", encoding="utf-8")

        sb = create_sandbox(self.repo, "t1")
        try:
            # 叠加成功:未提交改动与未跟踪文件都在
            self.assertEqual((sb.worktree / "a.txt").read_text("utf-8"), "v2\n")
            self.assertEqual((sb.worktree / "b.txt").read_text("utf-8"), "new\n")
            # 密钥绝不进沙箱
            self.assertFalse((sb.worktree / ".personai").exists())

            # 基线固化后,未改动时 diff 为空
            self.assertTrue(collect_diff(sb).is_empty)

            # 模拟编码 CLI:编辑 + 新文件
            (sb.worktree / "a.txt").write_text("v3\n", encoding="utf-8")
            (sb.worktree / "c.txt").write_text("c\n", encoding="utf-8")
            diff = collect_diff(sb)
            self.assertFalse(diff.is_empty)
            self.assertEqual(diff.files_changed, 2)
            self.assertIn("a.txt", diff.stat)

            # 应用回主工作区
            apply_patch_to_repo(self.repo, diff.patch)
            self.assertEqual((self.repo / "a.txt").read_text("utf-8"), "v3\n")
            self.assertEqual((self.repo / "c.txt").read_text("utf-8"), "c\n")
        finally:
            dispose_sandbox(sb)
        self.assertFalse(sb.worktree.exists())
        out = subprocess.run(
            ["git", "branch", "--list", "selfedit/*"],
            cwd=str(self.repo),
            capture_output=True,
            check=True,
        )
        self.assertEqual((out.stdout or b"").decode("utf-8", "replace").strip(), "")

    def test_apply_conflict_changes_nothing(self) -> None:
        (self.repo / "a.txt").write_text("v2\n", encoding="utf-8")
        sb = create_sandbox(self.repo, "t2")
        try:
            (sb.worktree / "a.txt").write_text("v3\n", encoding="utf-8")
            (sb.worktree / "d.txt").write_text("d\n", encoding="utf-8")
            diff = collect_diff(sb)
        finally:
            dispose_sandbox(sb)

        # 用户随后把主树 a.txt 改成冲突内容 → apply 必须整体失败
        (self.repo / "a.txt").write_text("conflict\n", encoding="utf-8")
        with self.assertRaises(SandboxError):
            apply_patch_to_repo(self.repo, diff.patch)
        # --check 先行:连没冲突的 d.txt 也一个字节不落盘
        self.assertFalse((self.repo / "d.txt").exists())
        self.assertEqual((self.repo / "a.txt").read_text("utf-8"), "conflict\n")


if __name__ == "__main__":
    unittest.main()
