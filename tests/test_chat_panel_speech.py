"""续说合并与历史截断的纯函数单测。

只测模块级纯函数，不实例化 ChatPanel（构造会起定时器/拉常驻监听）。
"""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from personai.agent.harness import HarnessRuntime
from personai.agent import conversation as cp  # noqa: E402
from personai.desktop.voice_flow import join_speech_fragments  # noqa: E402


class JoinSpeechFragmentsTests(unittest.TestCase):
    def test_chinese_fragments_get_comma(self) -> None:
        # Paraformer 不输出标点，两段中文之间补逗号保留停顿感
        self.assertEqual(
            join_speech_fragments("帮我看看现在的屏幕", "然后记一下"),
            "帮我看看现在的屏幕，然后记一下",
        )

    def test_existing_punctuation_is_respected(self) -> None:
        # Whisper 带标点：前段已有结尾标点就直接接，不再叠一个逗号
        self.assertEqual(
            join_speech_fragments("帮我看看屏幕，", "然后记一下"),
            "帮我看看屏幕，然后记一下",
        )
        self.assertEqual(
            join_speech_fragments("等一下…", "算了"), "等一下…算了"
        )

    def test_latin_fragments_get_space(self) -> None:
        self.assertEqual(
            join_speech_fragments("open the", "config file"), "open the config file"
        )

    def test_mixed_script_uses_space(self) -> None:
        # 中英混说时不补中文逗号（末字或首字非 CJK）
        self.assertEqual(
            join_speech_fragments("帮我打开 VSCode", "然后跑测试"),
            "帮我打开 VSCode 然后跑测试",
        )

    def test_empty_side_returns_other(self) -> None:
        self.assertEqual(join_speech_fragments("", "你好"), "你好")
        self.assertEqual(join_speech_fragments("你好", ""), "你好")
        self.assertEqual(join_speech_fragments("", ""), "")

    def test_surrounding_whitespace_is_trimmed(self) -> None:
        self.assertEqual(
            join_speech_fragments("  帮我看看屏幕 ", " 然后记一下  "),
            "帮我看看屏幕，然后记一下",
        )


class TailHistoryTests(unittest.TestCase):
    """上发历史截断:常驻应用的 token 成本不许随聊天时长线性涨。"""

    @staticmethod
    def _msgs(n: int) -> list[dict]:
        out = []
        for i in range(n):
            out.append({"role": "user", "content": f"u{i}"})
            out.append({"role": "assistant", "content": f"a{i}"})
        return out

    def test_short_history_passes_through(self) -> None:
        msgs = self._msgs(3)
        with patch.object(cp, "load_app_config", return_value={}):
            self.assertEqual(cp.tail_history(msgs), msgs)

    def test_long_history_keeps_recent_tail(self) -> None:
        msgs = self._msgs(100)  # 200 条
        with patch.object(
            cp, "load_app_config", return_value={"chatHistoryMaxMessages": 10}
        ):
            tail = cp.tail_history(msgs)
        self.assertEqual(len(tail), 10)
        self.assertEqual(tail[-1], msgs[-1])
        self.assertEqual(tail[0]["role"], "user", "截断后不许以 assistant 开头")

    def test_head_assistant_is_dropped_after_cut(self) -> None:
        msgs = self._msgs(50)
        with patch.object(
            cp, "load_app_config", return_value={"chatHistoryMaxMessages": 9}
        ):
            tail = cp.tail_history(msgs)
        # 9 条切进来必然以 assistant 开头 → 丢 1 条
        self.assertEqual(len(tail), 8)
        self.assertEqual(tail[0]["role"], "user")

    def test_zero_disables_limit(self) -> None:
        msgs = self._msgs(100)
        with patch.object(
            cp, "load_app_config", return_value={"chatHistoryMaxMessages": 0}
        ):
            self.assertEqual(len(cp.tail_history(msgs)), 200)

    def test_garbage_config_falls_back_to_default(self) -> None:
        msgs = self._msgs(100)
        with patch.object(
            cp, "load_app_config", return_value={"chatHistoryMaxMessages": "很多"}
        ):
            tail = cp.tail_history(msgs)
        self.assertEqual(len(tail), cp.DEFAULT_HISTORY_MAX_MESSAGES)

    def test_does_not_mutate_original(self) -> None:
        msgs = self._msgs(100)
        with patch.object(
            cp, "load_app_config", return_value={"chatHistoryMaxMessages": 10}
        ):
            cp.tail_history(msgs)
        self.assertEqual(len(msgs), 200)


if __name__ == "__main__":
    unittest.main()


class ConfirmFlowPassphraseTests(unittest.TestCase):
    """真实 ChatPanel 的确认流程：强确认要念数字，普通确认一句话就行。"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import threading
        from unittest.mock import patch

        from personai.desktop.chat_panel import ChatPanel

        self.config = patch("personai.desktop.chat_panel.load_app_config", return_value={})
        self.config.start()
        self.addCleanup(self.config.stop)
        self.panel = ChatPanel(harness=HarnessRuntime())
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.close)
        self.spoken: list = []
        self.panel.confirm_speech_requested.connect(self.spoken.append)
        self.panel._voice.last_input_via_voice = True
        self.evt = threading.Event()

    def _request(self, interaction):
        box: dict = {}
        self.panel._on_confirm_request(interaction, box, self.evt)
        return box

    def _strong(self):
        from personai.tools.voice_confirm import passphrase_for

        interaction = {
            "interactionId": "tool-confirm-qt-1",
            "strongConfirm": True,
            "risk": "high",
            "action": {"name": "set_capability",
                       "arguments": {"capability": "webAccess", "enabled": True}},
        }
        return interaction, passphrase_for(interaction)

    def test_strong_confirm_asks_for_digits(self):
        interaction, _ = self._strong()
        self._request(interaction)
        self.assertTrue(self.spoken)
        self.assertIn("请跟我念", self.spoken[0])
        self.assertIn("数字", self.panel.status_label.text())

    def test_typing_yes_resolves_strong_confirm(self):
        interaction, _ = self._strong()
        box = self._request(interaction)
        # 打字路径（_send 里调用，voice=False）
        self.panel._voice.resolve_confirm("可以")
        self.assertTrue(self.evt.is_set())
        self.assertEqual(box["approval"]["decision"], "approve")

    def test_voice_yes_alone_does_not_resolve_strong_confirm(self):
        interaction, digits = self._strong()
        box = self._request(interaction)
        self.panel._voice.resolve_confirm("可以", voice=True)
        self.assertFalse(self.evt.is_set(), "只说可以不该放行强确认")
        self.assertNotIn("approval", box)
        # 补问一次，且提示念数字
        self.assertEqual(len(self.spoken), 2)
        self.assertIn("数字", self.spoken[1])

    def test_voice_passphrase_resolves_strong_confirm(self):
        from personai.tools.voice_confirm import passphrase_words

        interaction, _ = self._strong()
        box = self._request(interaction)
        self.panel._voice.resolve_confirm(passphrase_words(interaction), voice=True)
        self.assertTrue(self.evt.is_set())
        self.assertEqual(box["approval"]["decision"], "approve")

    def test_plain_confirm_still_one_word(self):
        interaction = {
            "interactionId": "tool-confirm-qt-2",
            "risk": "medium",
            "action": {"name": "create_scheduled_job", "arguments": {"at": "08:00"}},
        }
        box = self._request(interaction)
        self.assertNotIn("请跟我念", self.spoken[0])
        self.panel._voice.resolve_confirm("可以", voice=True)
        self.assertTrue(self.evt.is_set())
        self.assertEqual(box["approval"]["decision"], "approve")
