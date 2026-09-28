"""语音重连退避：任何成因的重连风暴都不该拖垮界面。

真实事故：一个误报的掉线判定（在 100ms 的端点检测里轮询 source.error()，
而刚 start() 的 QAudioSource 就会报非 NoError）导致
「判定掉线 → 重连 → 重建 KWS → 又判定掉线」每秒一轮，实测 107 次。
GUI 线程被这个风暴打满，33ms 渲染定时器饿死，表现是「立绘不动了」。

误报本身已修，但这里钉的是第二道防线：就算再有别的成因触发连环失败，
重试间隔也必须指数退避，不能定频轰炸。
"""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from personai.desktop import chat_panel as cp  # noqa: E402


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])


class _Panel(cp.ChatPanel):
    """只装配退避逻辑用得到的字段，跳过整个 UI 构建。"""

    def __init__(self) -> None:  # noqa: D107
        self.scheduled: list[int] = []
        self._speech_always_cycle = True
        self._speech_recording = True
        self._speech_recognizing = False
        self._speech_fail_streak = 0
        self._messages = []

    # —— 把这条链路上会碰到的 UI 副作用全部短路 ——
    def _schedule_always_listening(self, delay_ms: int = 450) -> None:
        self.scheduled.append(delay_ms)

    def _set_status(self, text: str) -> None:
        pass

    def _sync_input_enabled(self) -> None:
        pass


class _FakeBtn:
    def setText(self, _t) -> None:
        pass


def _panel() -> _Panel:
    p = _Panel()
    p.mic_btn = _FakeBtn()
    return p


class SpeechBackoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = _ensure_app()

    def test_delay_grows_exponentially(self) -> None:
        p = _panel()
        for _ in range(5):
            p._speech_always_cycle = True
            cp.ChatPanel._on_speech_failed(p, "掉线")

        self.assertEqual(p.scheduled, [800, 1600, 3200, 6400, 12800])

    def test_delay_is_capped(self) -> None:
        p = _panel()
        for _ in range(12):
            p._speech_always_cycle = True
            cp.ChatPanel._on_speech_failed(p, "掉线")

        self.assertLessEqual(max(p.scheduled), 30_000, "退避要封顶,不能无限拉长")
        self.assertEqual(p.scheduled[-1], 30_000)

    def test_storm_is_far_slower_than_one_per_second(self) -> None:
        # 事故现场是每秒一次;退避后 10 次失败累计等待必须远超 10 秒
        p = _panel()
        for _ in range(10):
            p._speech_always_cycle = True
            cp.ChatPanel._on_speech_failed(p, "掉线")

        self.assertGreater(
            sum(p.scheduled) / 1000, 60, "10 次失败的累计退避应远超一分钟"
        )

    def test_successful_transcription_clears_backoff(self) -> None:
        p = _panel()
        for _ in range(4):
            p._speech_always_cycle = True
            cp.ChatPanel._on_speech_failed(p, "掉线")
        self.assertEqual(p._speech_fail_streak, 4)

        p._speech_always_cycle = False
        try:
            cp.ChatPanel._on_speech_transcribed(p, "你好")
        except Exception:  # noqa: BLE001 — 后续 UI 流程不在本测试范围
            pass

        self.assertEqual(
            p._speech_fail_streak, 0, "真的转写出一句话就说明链路通了,必须解除退避"
        )

    def test_first_failure_is_still_quick(self) -> None:
        # 偶发失败不该被退避拖慢:第一次仍然 800ms
        p = _panel()
        cp.ChatPanel._on_speech_failed(p, "掉线")
        self.assertEqual(p.scheduled, [800])

    def test_non_always_cycle_does_not_reschedule(self) -> None:
        p = _panel()
        p._speech_always_cycle = False
        cp.ChatPanel._on_speech_failed(p, "掉线")
        self.assertEqual(p.scheduled, [], "手动听写失败不该拉起常驻监听")


if __name__ == "__main__":
    unittest.main()
