"""启动时必须在日志第一行写清楚跑的是哪份代码。

反复出现过这样的死循环：改完、提交、让用户重启，用户说「还是不行」，
而实际上他跑的是没重启的旧进程、或另一条路径下的旧副本。日志里没有
任何东西能区分这两种情况，于是每一轮都要重新猜一遍。

这组测试钉住：指纹必须包含能定位「哪份代码」的信息，且**取不到版本时
绝不能挡住启动**——诊断信息再有用也不能比应用本身更重要。
"""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from personai import build_info
from personai.build_info import build_fingerprint


class BuildFingerprintTests(unittest.TestCase):
    def test_contains_pid_and_root(self) -> None:
        fp = build_fingerprint()
        self.assertIn(str(os.getpid()), fp, "要能对上具体进程")
        self.assertIn("运行目录", fp, "要能看出跑的是哪个目录下的副本")

    def test_contains_source_mtime(self) -> None:
        # 即使不是 git 仓库,也要能看出源码新旧
        self.assertIn("源码最后修改", build_fingerprint())

    def test_reports_commit_when_available(self) -> None:
        fp = build_fingerprint()
        self.assertIn("提交", fp)

    def test_marks_uncommitted_changes(self) -> None:
        """有未提交改动时要标出来——否则「提交号对得上」会给人虚假的安心。"""
        with patch.object(build_info, "_git_describe", return_value="abc1234+改动"):
            self.assertIn("+改动", build_fingerprint())

    def test_survives_missing_git(self) -> None:
        with patch.object(build_info.subprocess, "run", side_effect=OSError("no git")):
            fp = build_fingerprint()
        self.assertIn("运行目录", fp, "没有 git 也要照常给出指纹")

    def test_git_failure_never_raises(self) -> None:
        with patch.object(
            build_info.subprocess, "run", side_effect=RuntimeError("boom")
        ):
            self.assertEqual(build_info._git_describe(build_info.Path(".")), "")

    def test_frozen_build_is_labelled(self) -> None:
        with patch.object(build_info.sys, "frozen", True, create=True):
            self.assertIn("打包版", build_fingerprint())

    def test_startup_logs_the_fingerprint(self) -> None:
        """接线不能掉：app.run 必须真的把它打出来。"""
        import inspect

        from personai import app

        src = inspect.getsource(app.run)
        self.assertIn("build_fingerprint", src)
        self.assertIn("PersonAI 启动", src)


if __name__ == "__main__":
    unittest.main()
