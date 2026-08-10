"""gal_commentary_agent 纯逻辑单测：触发节流 + 响应解析。

刻意不碰真实 LLM / 截图 / Windows：`maybe_decide` 走注入的假模型，
`should_consult` / `_parse` / `_fallback` 都是纯函数。
重点验证容易回归的两件事：
  1. 节流：普通对话不打扰桌宠，只有选项/CG暖场才触发
  2. 解析：模型回 JSON（含反引号）能解析，下标越界/坏 JSON 能安全回退
"""
from __future__ import annotations

import unittest

from personai.automation.gal_commentary_agent import (
    GalCommentaryAgent,
    GalCommentaryConfig,
    GalCommentaryDecision,
)
from personai.automation.types import ClickTarget, OCRResult


def _block(text: str) -> OCRResult:
    return OCRResult(text=text, confidence=0.9, bbox=(0, 0, 10, 10))


def _choices(n: int = 3):
    return [
        (f"选项{i}", ClickTarget(x=100, y=100 + i * 50, description="t"))
        for i in range(n)
    ]


class ShouldConsultTest(unittest.TestCase):
    def test_disabled_never_consults(self) -> None:
        agent = GalCommentaryAgent()  # enabled 默认 False
        should, _r = agent.should_consult("choice", choices_exist=True)
        self.assertFalse(should)

    def _agent(self, **kw):
        return GalCommentaryAgent(config=GalCommentaryConfig(**kw))

    def test_choice_always_consults(self) -> None:
        agent = self._agent(enabled=True)
        should, reason = agent.should_consult("choice", choices_exist=True)
        self.assertTrue(should)
        self.assertIn("选项", reason)

    def test_dialogue_quiet_by_default(self) -> None:
        agent = self._agent(enabled=True)
        should, _ = agent.should_consult("dialogue", choices_exist=False)
        self.assertFalse(should)

    def test_dialogue_warms_up_after_interval(self) -> None:
        # warmup_interval=3：连续 3 轮 dialogue 后触发一句，接着计数归零
        agent = self._agent(enabled=True, warmup_interval=3)
        for _ in range(2):
            self.assertFalse(
                agent.should_consult("dialogue", choices_exist=False)[0]
            )
        self.assertTrue(agent.should_consult("dialogue", choices_exist=False)[0])
        # 归零后下一轮又静默
        self.assertFalse(
            agent.should_consult("dialogue", choices_exist=False)[0]
        )

    def test_cg_limited_by_interval(self) -> None:
        agent = self._agent(enabled=True, cg_interval=3)
        # 前两个 CG 不说话，第 3 个才说
        self.assertFalse(agent.should_consult("cg", choices_exist=False)[0])
        self.assertFalse(agent.should_consult("cg", choices_exist=False)[0])
        self.assertTrue(agent.should_consult("cg", choices_exist=False)[0])

    def test_unknown_never_consults(self) -> None:
        agent = self._agent(enabled=True)
        self.assertFalse(agent.should_consult("unknown", choices_exist=False)[0])


class ParseTest(unittest.TestCase):
    def test_parses_plain_json(self) -> None:
        agent = GalCommentaryAgent()
        d = agent._parse(
            '{"choice": 2, "comment": "我选天台"}', "choice", _choices()
        )
        self.assertEqual(d.choice, 2)
        self.assertEqual(d.comment, "我选天台")

    def test_parses_fenced_json(self) -> None:
        agent = GalCommentaryAgent()
        raw = '```json\n{"choice": 0, "comment": "图书馆见"}\n```'
        d = agent._parse(raw, "choice", _choices())
        self.assertEqual(d.choice, 0)
        self.assertEqual(d.comment, "图书馆见")

    def test_choice_out_of_range_falls_back_to_zero(self) -> None:
        agent = GalCommentaryAgent()
        d = agent._parse('{"choice": 99, "comment": ""}', "choice", _choices())
        self.assertEqual(d.choice, 0)

    def test_non_choice_ignores_choice_field(self) -> None:
        agent = GalCommentaryAgent()
        # dialogue 帧即使模型给了 choice 也不允许选，保证不会在正文里乱点
        d = agent._parse(
            '{"choice": 1, "comment": "这谁顶得住"}', "dialogue", None
        )
        self.assertIsNone(d.choice)
        self.assertEqual(d.comment, "这谁顶得住")

    def test_mangled_json_falls_back_text(self) -> None:
        agent = GalCommentaryAgent()
        d = agent._parse("我觉得选 [1] 比较好", "choice", _choices())
        self.assertEqual(d.choice, 1)
        self.assertIn("我觉得", d.comment)

    def test_fallback_no_choice_when_not_choice_state(self) -> None:
        agent = GalCommentaryAgent()
        d = agent._parse("这画面绝了", "cg", None)
        self.assertIsNone(d.choice)
        self.assertIn("这画面", d.comment)


class MaybeDecideTest(unittest.TestCase):
    def test_quiet_dialogue_returns_none(self) -> None:
        # enabled 但默认对话不触发 -> 不调模型，返回 None
        agent = GalCommentaryAgent(
            config=GalCommentaryConfig(enabled=True),
            model_override="should not be called",
        )
        result = agent.maybe_decide(
            state="dialogue", ocr_results=[], frame_jpeg_bytes=None
        )
        self.assertIsNone(result)

    def test_choice_forwards_choice_to_player(self) -> None:
        # 选项界面触发模型，模型返回下标 1
        agent = GalCommentaryAgent(
            config=GalCommentaryConfig(enabled=True),
            model_override='{"choice": 1, "comment": "我选教室"}',
        )
        d = agent.maybe_decide(
            state="choice",
            ocr_results=[_block("A"), _block("B")],
            frame_jpeg_bytes=b"jpeg",
            choices=_choices(),
        )
        self.assertEqual(d.choice, 1)
        self.assertEqual(d.comment, "我选教室")

    def test_model_exception_returns_safe_default(self) -> None:
        def boom(_texts):
            raise RuntimeError("model down")

        agent = GalCommentaryAgent(
            config=GalCommentaryConfig(enabled=True),
            model_override=boom,
        )
        d = agent.maybe_decide(
            state="choice",
            ocr_results=[],
            frame_jpeg_bytes=None,
            choices=_choices(),
        )
        self.assertIsNotNone(d)
        self.assertIsNone(d.choice)
        self.assertEqual(d.comment, "")


if __name__ == "__main__":
    unittest.main()
