"""VisionWatcherService 生命周期单测:restart 不得复活阻塞中的旧线程。

背景:stop() 只 join 2s,而 vision HTTP 调用最长 ~30s。修复前 stop/start
复用同一个 _stop_event(stop set → start clear),阻塞中的旧线程醒来看到
「未停止」→ 与新线程并行截图。修复后每代线程持有自己的 Event:旧线程
攥着的旧旗保持 set,醒来必退。

用 stub _run 模拟阻塞(不 import mss/不发 HTTP),patch sidecar 配置。
"""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from personai.services.vision_watcher_service import VisionWatcherService  # noqa: E402

_CFG = {"vision_watcher": {"enabled": True, "interval_seconds": 30}}


class VisionRestartTests(unittest.TestCase):
    def setUp(self) -> None:
        self._old_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name

    def tearDown(self) -> None:
        if self._old_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_dir
        self._tmp.cleanup()

    def test_restart_gives_new_event_and_old_thread_stays_stopped(self) -> None:
        svc = VisionWatcherService()
        events_seen: list[threading.Event] = []
        blocker = threading.Event()  # 模拟卡在 HTTP:无视 stop,等外部放行
        exited = threading.Event()

        def stub_run(cfg: dict, stop_event: threading.Event) -> None:
            events_seen.append(stop_event)
            if len(events_seen) == 1:
                blocker.wait(10.0)  # 第一代:装作阻塞在 30s HTTP 里
                # 醒来后照抄真实 _run 的循环判定
                if stop_event.is_set():
                    exited.set()
                    return
            else:
                stop_event.wait(10.0)  # 第二代:正常等停止

        svc._run = stub_run  # type: ignore[method-assign]
        with patch(
            "sidecar.vision_watcher.config.load_config", return_value=_CFG
        ):
            svc.start()
            self.assertEqual(len(events_seen), 1)
            first_event = svc._stop_event
            self.assertIs(events_seen[0], first_event)

            t0 = time.monotonic()
            svc.stop()  # join(2.0) 等不到阻塞线程,超时放手
            self.assertGreaterEqual(time.monotonic() - t0, 1.9)
            self.assertTrue(first_event.is_set())

            svc.start()  # restart 的后半段
            second_event = svc._stop_event

        # 核心断言:两代 Event 是不同对象;旧旗保持 set,新旗未 set
        self.assertIsNot(second_event, first_event)
        self.assertTrue(first_event.is_set(), "旧线程的停止旗不许被 clear")
        self.assertFalse(second_event.is_set())

        # 放行「HTTP」:旧线程醒来看到自己的旗已 set → 退出而非复活
        blocker.set()
        self.assertTrue(exited.wait(2.0), "旧线程醒来后没有按停止旗退出")

        svc.stop()  # 收尾第二代

    def test_stop_then_start_from_clean_state(self) -> None:
        svc = VisionWatcherService()
        started = threading.Event()

        def stub_run(cfg: dict, stop_event: threading.Event) -> None:
            started.set()
            stop_event.wait(10.0)

        svc._run = stub_run  # type: ignore[method-assign]
        with patch(
            "sidecar.vision_watcher.config.load_config", return_value=_CFG
        ):
            svc.start()
            self.assertTrue(started.wait(2.0))
            svc.stop()
        self.assertIsNone(svc._thread)


if __name__ == "__main__":
    unittest.main()
