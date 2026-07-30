from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from personai.config import atomic_write_json
from personai.selfedit import store
from personai.selfedit.runner import RunnerResult
from personai.selfedit.service import apply_change, propose_code_change, reject_change
from personai.selfedit.tool import maybe_register_selfedit_tool
from personai.tools.policy import SelfEditConfig, load_selfedit_config
from personai.tools.registry import (
    ToolRegistry,
    get_default_registry,
    reset_default_registry_for_tests,
)


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t.local", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
    )


class SelfEditServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        base = Path(self._tmp.name)
        self.data_dir = base / "data"
        self.data_dir.mkdir()
        self._old_env = os.environ.get("PERSONAI_DATA_DIR")
        os.environ["PERSONAI_DATA_DIR"] = str(self.data_dir)

        self.repo = base / "repo"
        self.repo.mkdir()
        _git(["init", "-q"], self.repo)
        (self.repo / "hello.py").write_text("print('v1')\n", encoding="utf-8")
        _git(["add", "-A"], self.repo)
        _git(["commit", "-q", "-m", "init"], self.repo)

        self.cfg = SelfEditConfig(enabled=True)

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_env
        reset_default_registry_for_tests()
        self._tmp.cleanup()

    def test_disabled_config_fails_cleanly(self) -> None:
        record = propose_code_change(
            "改点东西", config=SelfEditConfig(enabled=False), repo_root=self.repo
        )
        self.assertEqual(record["status"], store.STATUS_FAILED)
        self.assertIn("未开启", record["error"])

    def test_propose_apply_roundtrip(self) -> None:
        def fake_runner(worktree, task, **kwargs):
            Path(worktree, "hello.py").write_text("print('v2')\n", encoding="utf-8")
            return RunnerResult(ok=True, summary="改好了")

        record = propose_code_change(
            "把 v1 改成 v2", config=self.cfg, repo_root=self.repo, runner=fake_runner
        )
        self.assertEqual(record["status"], store.STATUS_PENDING)
        self.assertEqual(record["filesChanged"], 1)
        self.assertTrue(store.patch_path(record["id"]).exists())
        # worktree 已清理;主树未被动过
        self.assertFalse((self.repo / ".personai" / "worktrees" / record["id"]).exists())
        self.assertEqual((self.repo / "hello.py").read_text("utf-8"), "print('v1')\n")

        applied = apply_change(record["id"], repo_root=self.repo)
        self.assertEqual(applied["status"], store.STATUS_APPLIED)
        self.assertEqual((self.repo / "hello.py").read_text("utf-8"), "print('v2')\n")
        # 二次应用被拒
        with self.assertRaises(ValueError):
            apply_change(record["id"], repo_root=self.repo)

    def test_empty_diff(self) -> None:
        def noop_runner(worktree, task, **kwargs):
            return RunnerResult(ok=True, summary="无需改动")

        record = propose_code_change(
            "看看要不要改", config=self.cfg, repo_root=self.repo, runner=noop_runner
        )
        self.assertEqual(record["status"], store.STATUS_EMPTY)

    def test_runner_failure(self) -> None:
        def bad_runner(worktree, task, **kwargs):
            return RunnerResult(ok=False, error="CLI 崩了")

        record = propose_code_change(
            "x", config=self.cfg, repo_root=self.repo, runner=bad_runner
        )
        self.assertEqual(record["status"], store.STATUS_FAILED)
        self.assertIn("CLI", record["error"])

    def test_reject_keeps_main_tree(self) -> None:
        def fake_runner(worktree, task, **kwargs):
            Path(worktree, "n.txt").write_text("n\n", encoding="utf-8")
            return RunnerResult(ok=True)

        record = propose_code_change(
            "加个文件", config=self.cfg, repo_root=self.repo, runner=fake_runner
        )
        rejected = reject_change(record["id"])
        self.assertEqual(rejected["status"], store.STATUS_REJECTED)
        self.assertFalse((self.repo / "n.txt").exists())

    def test_oversize_diff_discarded(self) -> None:
        def big_runner(worktree, task, **kwargs):
            Path(worktree, "big.txt").write_text("x" * 50_000, encoding="utf-8")
            return RunnerResult(ok=True)

        cfg = SelfEditConfig(enabled=True, max_diff_bytes=10_000)
        record = propose_code_change(
            "大改", config=cfg, repo_root=self.repo, runner=big_runner
        )
        self.assertEqual(record["status"], store.STATUS_FAILED)
        self.assertIn("过大", record["error"])
        self.assertFalse(store.patch_path(record["id"]).exists())

    # ── 注册门控:默认零暴露 ──

    def test_registry_excludes_tool_by_default(self) -> None:
        reset_default_registry_for_tests()
        reg = get_default_registry()
        self.assertIsNone(reg.get("propose_code_change"))

    def test_registry_includes_tool_when_enabled(self) -> None:
        atomic_write_json(
            self.data_dir / "app-config.json",
            {"tools": {"selfEdit": {"enabled": True}}},
        )
        self.assertTrue(load_selfedit_config().enabled)
        reg = ToolRegistry()
        maybe_register_selfedit_tool(reg)
        self.assertIsNotNone(reg.get("propose_code_change"))

    def test_store_rejects_bad_id(self) -> None:
        with self.assertRaises(ValueError):
            store.patch_path("../evil")


if __name__ == "__main__":
    unittest.main()
