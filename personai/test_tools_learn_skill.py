"""learn_skill 单测：门控、来源、大小上限、安全审查 fail-closed、落盘。

审查模型与网络全用 patch 注入；落盘走临时目录。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from personai.tools import learn_skill
from personai.tools.policy import LearnSkillConfig, load_learnskill_config
from personai.tools.registry import ToolRegistry
from personai.tools import voice_confirm


def _cfg(enabled: bool = True, max_bytes: int = 50_000) -> LearnSkillConfig:
    return LearnSkillConfig(enabled=enabled, max_bytes=max_bytes)


class SanitizeNameTest(unittest.TestCase):
    def test_keeps_cjk_and_ascii(self) -> None:
        self.assertEqual(
            learn_skill.sanitize_skill_name("周报-模板 v2"), "周报-模板-v2"
        )

    def test_strips_path_traversal(self) -> None:
        slug = learn_skill.sanitize_skill_name("../../etc/passwd")
        self.assertNotIn("/", slug)
        self.assertNotIn("..", slug)

    def test_clips_length(self) -> None:
        self.assertLessEqual(len(learn_skill.sanitize_skill_name("x" * 200)), 60)


class LearnSkillGateTest(unittest.TestCase):
    def test_disabled_rejected(self) -> None:
        with patch.object(learn_skill, "load_learnskill_config", return_value=_cfg(False)):
            r = learn_skill.tool_learn_skill({"name": "x", "content": "y"})
        self.assertFalse(r.ok)
        self.assertIn("未开启", r.error)

    def test_missing_name_rejected(self) -> None:
        with patch.object(learn_skill, "load_learnskill_config", return_value=_cfg()):
            r = learn_skill.tool_learn_skill({"content": "y"})
        self.assertFalse(r.ok)

    def test_missing_content_and_url_rejected(self) -> None:
        with patch.object(learn_skill, "load_learnskill_config", return_value=_cfg()):
            r = learn_skill.tool_learn_skill({"name": "x"})
        self.assertFalse(r.ok)

    def test_oversize_rejected(self) -> None:
        with patch.object(
            learn_skill, "load_learnskill_config", return_value=_cfg(max_bytes=1_000)
        ):
            r = learn_skill.tool_learn_skill({"name": "x", "content": "字" * 2_000})
        self.assertFalse(r.ok)
        self.assertIn("上限", r.error)


class ReviewTest(unittest.TestCase):
    def _run(self, review_result: tuple[bool, str], tmp: Path):
        with patch.object(
            learn_skill, "load_learnskill_config", return_value=_cfg()
        ), patch.object(
            learn_skill, "_review_content", return_value=review_result
        ), patch.object(
            learn_skill, "_learned_root", return_value=tmp
        ):
            return learn_skill.tool_learn_skill(
                {"name": "写周报", "content": "先列成果，再列风险。"}
            )

    def test_unsafe_rejected_nothing_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            r = self._run((False, "包含提示词注入"), root)
            self.assertFalse(r.ok)
            self.assertIn("安全审查未通过", r.error)
            self.assertEqual(list(root.glob("*.md")), [])

    def test_safe_installed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            r = self._run((True, ""), root)
            self.assertTrue(r.ok, r.error)
            files = list(root.glob("*.md"))
            self.assertEqual(len(files), 1)
            text = files[0].read_text("utf-8")
            self.assertIn("# 写周报", text)
            self.assertIn("已通过安全审查", text)
            self.assertIn("先列成果", text)

    def test_review_failure_fail_closed(self) -> None:
        # 审查模型打不通 → 拒绝，而不是放行
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            learn_skill, "load_learnskill_config", return_value=_cfg()
        ), patch.object(
            learn_skill, "_learned_root", return_value=Path(tmp)
        ), patch(
            "personai.provider_client.complete_chat",
            side_effect=RuntimeError("网络错误"),
        ):
            r = learn_skill.tool_learn_skill({"name": "x", "content": "y"})
        self.assertFalse(r.ok)
        self.assertIn("安全审查", r.error)


class ReviewParseTest(unittest.TestCase):
    def _review(self, raw: str) -> tuple[bool, str]:
        with patch("personai.provider_client.complete_chat", return_value=raw), patch(
            "personai.provider_client.resolve_model_config_by_id", return_value=None
        ):
            return learn_skill._review_content("x", "y", _cfg())

    def test_safe_json(self) -> None:
        ok, _ = self._review('{"safe": true, "reason": "普通教程"}')
        self.assertTrue(ok)

    def test_unsafe_json(self) -> None:
        ok, reason = self._review('{"safe": false, "reason": "注入"}')
        self.assertFalse(ok)
        self.assertIn("注入", reason)

    def test_fenced_json(self) -> None:
        ok, _ = self._review('```json\n{"safe": true, "reason": ""}\n```')
        self.assertTrue(ok)

    def test_garbage_fail_closed(self) -> None:
        ok, _ = self._review("我觉得挺安全的")
        self.assertFalse(ok)


class UrlSourceTest(unittest.TestCase):
    def test_url_requires_webaccess(self) -> None:
        from personai.tools.policy import WebAccessConfig

        with patch.object(
            learn_skill, "load_learnskill_config", return_value=_cfg()
        ), patch(
            "personai.tools.policy.load_webaccess_config",
            return_value=WebAccessConfig(enabled=False),
        ), patch(
            "personai.tools.web.load_webaccess_config",
            return_value=WebAccessConfig(enabled=False),
        ):
            r = learn_skill.tool_learn_skill(
                {"name": "x", "url": "https://example.com/a"}
            )
        self.assertFalse(r.ok)
        self.assertIn("联网", r.error)


class InstallTest(unittest.TestCase):
    def test_dedup_filenames(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = learn_skill.install_skill("同名", "一", root=root)
            b = learn_skill.install_skill("同名", "二", root=root)
            self.assertNotEqual(a.name, b.name)
            self.assertTrue(a.exists() and b.exists())


class RegisterTest(unittest.TestCase):
    def _build(self, enabled: bool) -> ToolRegistry:
        reg = ToolRegistry()
        with patch.object(
            learn_skill,
            "load_learnskill_config",
            return_value=_cfg(enabled=enabled),
        ):
            learn_skill.maybe_register_learn_skill_tool(reg)
        return reg

    def test_disabled_not_registered(self) -> None:
        self.assertIsNone(self._build(False).get("learn_skill"))

    def test_enabled_registered_with_confirmation(self) -> None:
        spec = self._build(True).get("learn_skill")
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertTrue(spec.requires_confirmation)
        self.assertEqual(spec.risk, "high")


class ConfirmQuestionTest(unittest.TestCase):
    def test_learn_skill_question(self) -> None:
        q = voice_confirm.build_confirm_question(
            {"action": {"name": "learn_skill", "arguments": {"name": "写周报"}}}
        )
        self.assertIn("写周报", q)
        self.assertIn("学", q)


class PolicyDefaultTest(unittest.TestCase):
    def test_default_disabled(self) -> None:
        cfg = load_learnskill_config({})
        self.assertFalse(cfg.enabled)
        self.assertEqual(cfg.max_bytes, 50_000)


if __name__ == "__main__":
    unittest.main()
