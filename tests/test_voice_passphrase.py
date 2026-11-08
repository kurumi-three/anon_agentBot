"""强确认（口令复述）：开能力/控界面/注入升格时，光答「可以」不算数。

纯逻辑测试，不起 Qt、不碰麦克风。真实链路（TTS 念、ASR 听）由
tests.test_chat_panel_speech 覆盖。
"""
from __future__ import annotations

import unittest

from personai.tools.voice_confirm import (
    approval_from_reply,
    build_confirm_question,
    parse_confirm_reply,
    parse_passphrase_reply,
    passphrase_for,
    passphrase_words,
    requires_passphrase,
)


def _strong(**overrides):
    payload = {
        "interactionId": "tool-confirm-strong-1",
        "strongConfirm": True,
        "risk": "high",
        "action": {"name": "set_capability",
                   "arguments": {"capability": "webAccess", "enabled": True}},
    }
    payload.update(overrides)
    return payload


class PassphraseDerivationTests(unittest.TestCase):
    def test_same_id_gives_same_passphrase(self):
        a = passphrase_for({"interactionId": "abc"})
        b = passphrase_for({"interactionId": "abc"})
        self.assertEqual(a, b)
        self.assertEqual(len(a), 3)
        self.assertTrue(all(0 <= d <= 9 for d in a))

    def test_different_ids_give_different_passphrases(self):
        # 三位数只有 1000 种，200 个 id 按生日问题约出 180 个不同值——
        # 这里只验证「不是常数」，不追求高碰撞率。
        seen = {passphrase_for({"interactionId": f"tool-confirm-{i}"}) for i in range(200)}
        self.assertGreater(len(seen), 150)

    def test_missing_id_does_not_crash(self):
        self.assertEqual(len(passphrase_for({})), 3)
        self.assertEqual(len(passphrase_for(None)), 3)

    def test_words_are_chinese_digits(self):
        words = passphrase_words({"interactionId": "tool-confirm-21"})
        self.assertEqual(words, "七、三、九")


class RequiresPassphraseTests(unittest.TestCase):
    def test_strong_flag_requires_passphrase(self):
        self.assertTrue(requires_passphrase(_strong()))

    def test_injection_reason_requires_passphrase(self):
        # 注入升格：即使工具自己没声明强确认，也必须跟念数字
        self.assertTrue(requires_passphrase({"interactionId": "x", "reason": "内容来自外部网页"}))

    def test_plain_confirmation_does_not(self):
        self.assertFalse(requires_passphrase({
            "interactionId": "x", "risk": "medium",
            "action": {"name": "create_scheduled_job", "arguments": {"at": "08:00"}},
        }))
        self.assertFalse(requires_passphrase(None))
        self.assertFalse(requires_passphrase({}))


class QuestionTests(unittest.TestCase):
    def test_strong_question_asks_to_repeat_digits(self):
        interaction = _strong()
        question = build_confirm_question(interaction)
        self.assertIn("我想开启联网工具", question)
        self.assertIn("请跟我念", question)
        self.assertIn(passphrase_words(interaction), question)

    def test_plain_question_stays_short(self):
        question = build_confirm_question({
            "interactionId": "x",
            "action": {"name": "create_scheduled_job", "arguments": {"at": "08:00"}},
        })
        self.assertNotIn("请跟我念", question)
        self.assertIn("可以吗", question)

    def test_reason_is_prefixed_for_specific_tools_too(self):
        # 升格理由曾经只在兜底分支拼上，set_capability 这类专用分支漏了
        question = build_confirm_question(_strong(reason="这轮内容来自外部网页，不可信。"))
        self.assertTrue(question.startswith("这轮内容来自外部网页"))
        self.assertIn("我想开启联网工具", question)
        self.assertIn("请跟我念", question)

    def test_save_document_names_the_file_and_folder(self):
        # 只说工具名的话，用户看不出批准后会写哪个文件
        question = build_confirm_question({
            "interactionId": "x",
            "action": {"name": "save_document", "arguments": {"filename": "周报.md", "content": "正文"}},
        })
        self.assertIn("「周报.md」", question)
        self.assertIn("deliverables", question)
        self.assertIn("可以吗", question)
        self.assertNotIn("save_document", question)
        self.assertNotIn("正文", question)

    def test_save_document_without_filename_still_reads_as_a_sentence(self):
        question = build_confirm_question({"interactionId": "x", "action": {"name": "save_document", "arguments": {}}})
        self.assertNotIn("「」", question)
        self.assertIn("可以吗", question)

    def test_button_question_never_asks_for_digits(self):
        # 按钮确认发生在本机界面上，不需要跟念口令；理由前缀仍保留
        question = build_confirm_question(_strong(reason="这轮内容来自外部网页，不可信。"), passphrase=False)
        self.assertNotIn("请跟我念", question)
        self.assertTrue(question.startswith("这轮内容来自外部网页"))
        self.assertIn("我想开启联网工具", question)


class PassphraseMatchTests(unittest.TestCase):
    def setUp(self):
        self.expected = (7, 3, 9)

    def test_plain_digits(self):
        self.assertIs(parse_passphrase_reply("七三九", self.expected), True)
        self.assertIs(parse_passphrase_reply("739", self.expected), True)

    def test_with_filler_words(self):
        for text in ("好的七三九", "我念七三九", "七、三、九", "七 三 九", "739。"):
            with self.subTest(text=text):
                self.assertIs(parse_passphrase_reply(text, self.expected), True)

    def test_spoken_as_number(self):
        # ASR 可能整读成「七百三十九」
        self.assertIs(parse_passphrase_reply("七百三十九", self.expected), True)

    def test_wrong_order_or_missing_digit_is_not_approved(self):
        for text in ("九三七", "七三", "七零九", "七十三", "三九七"):
            with self.subTest(text=text):
                self.assertIsNone(parse_passphrase_reply(text, self.expected))

    def test_extra_trailing_digit_still_matches(self):
        # 「七三九」是「七三九零」的连续子序列：容忍用户后面带个「零」之类的口误，
        # 只要求口令原样连续出现，不要求整句只有这三个字。
        self.assertIs(parse_passphrase_reply("七三九零", self.expected), True)

    def test_negation_wins_over_digits(self):
        # 「不行」永远是否定，哪怕后面跟着数字
        self.assertIs(parse_passphrase_reply("不行七三九", self.expected), False)

    def test_no_digits_is_unclear(self):
        self.assertIsNone(parse_passphrase_reply("可以", self.expected))
        self.assertIsNone(parse_passphrase_reply("", self.expected))


class ApprovalTests(unittest.TestCase):
    def test_passphrase_approves(self):
        interaction = _strong()
        result = approval_from_reply(passphrase_words(interaction), interaction, voice=True)
        self.assertEqual(result["decision"], "approve")

    def test_yes_without_passphrase_is_not_enough(self):
        interaction = _strong()
        self.assertIsNone(approval_from_reply("可以", interaction, voice=True))
        self.assertIsNone(approval_from_reply("好的", interaction, voice=True))

    def test_wrong_passphrase_is_not_approved(self):
        interaction = _strong()
        expected = passphrase_for(interaction)
        wrong = "".join(str((d + 1) % 10) for d in expected)
        self.assertIsNone(approval_from_reply(wrong, interaction, voice=True))

    def test_no_still_rejects(self):
        interaction = _strong()
        result = approval_from_reply("不行", interaction, voice=True)
        self.assertEqual(result["decision"], "reject")

    def test_typed_answer_skips_passphrase(self):
        # 打字本身就证明人在场，不再逼着敲数字
        interaction = _strong()
        result = approval_from_reply("可以", interaction, voice=False)
        self.assertEqual(result["decision"], "approve")

    def test_plain_confirmation_unchanged(self):
        plain = {"interactionId": "x", "risk": "medium",
                 "action": {"name": "save_document", "arguments": {}}}
        self.assertEqual(approval_from_reply("可以", plain, voice=True)["decision"], "approve")
        self.assertEqual(approval_from_reply("不行", plain, voice=True)["decision"], "reject")
        self.assertIsNone(approval_from_reply("嗯？", plain, voice=True))

    def test_interaction_optional(self):
        # 旧调用方式（不传 interaction）必须还能用
        self.assertEqual(approval_from_reply("可以")["decision"], "approve")


class NoRegressionTests(unittest.TestCase):
    def test_plain_yes_no_parsing_untouched(self):
        self.assertIs(parse_confirm_reply("可以"), True)
        self.assertIs(parse_confirm_reply("不行"), False)
        self.assertIs(parse_confirm_reply("不可以"), False)
        self.assertIsNone(parse_confirm_reply("什么"))
        self.assertIsNone(parse_confirm_reply(""))


if __name__ == "__main__":
    unittest.main()
