"""续说合并的纯函数单测：把被端点检测切开的两段语音拼回一句。

只测模块级纯函数，不实例化 ChatPanel（构造会起定时器/拉常驻监听）。
"""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from personai.chat_panel import join_speech_fragments  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
