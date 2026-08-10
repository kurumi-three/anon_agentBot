"""单实例锁单测:第二实例拿不到锁,释放后可再拿。

只测 acquire_instance_lock 助手,不拉起完整应用。QLockFile 是文件锁,
同进程内的第二个 QLockFile 对象同样拿不到——正好用来模拟第二实例。
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from personai.app import acquire_instance_lock  # noqa: E402


class InstanceLockTests(unittest.TestCase):
    def test_second_instance_is_rejected_until_first_releases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            first = acquire_instance_lock(data_dir)
            self.assertIsNotNone(first, "首个实例必须拿到锁")

            second = acquire_instance_lock(data_dir)
            self.assertIsNone(second, "锁被持有时第二实例必须被拒")

            first.unlock()
            third = acquire_instance_lock(data_dir)
            self.assertIsNotNone(third, "释放后必须可以再拿")
            third.unlock()

    def test_lock_file_lives_in_data_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            lock = acquire_instance_lock(data_dir)
            self.assertIsNotNone(lock)
            self.assertTrue((data_dir / "instance.lock").exists())
            lock.unlock()


if __name__ == "__main__":
    unittest.main()
