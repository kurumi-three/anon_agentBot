"""Structured helper work-profile behavior and prompt integration tests."""

from __future__ import annotations

import unittest

from personai import member_profiles
from personai.delegation import _worker_system, _workers_roster
from personai.discussion import _participants_roster, _speaker_system


class MemberProfilesTest(unittest.TestCase):
    def test_presets_are_complete_and_return_defensive_condition_lists(self) -> None:
        presets = member_profiles.list_profile_presets()
        by_id = {item["id"]: item for item in presets}

        self.assertEqual(
            set(by_id),
            {"general", "research", "execution", "review", "planning", "custom"},
        )
        for preset_id in ("general", "research", "execution", "review", "planning"):
            self.assertTrue(by_id[preset_id]["description"])
            self.assertTrue(by_id[preset_id]["instructions"])
            self.assertTrue(by_id[preset_id]["callConditions"])

        by_id["general"]["callConditions"].append("mutated")
        fresh = member_profiles.get_profile_preset("general")
        self.assertNotIn("mutated", fresh["callConditions"])

    def test_call_conditions_accept_newlines_and_remove_blank_duplicates(self) -> None:
        normalized = member_profiles.normalize_call_conditions(
            "发布决策前调用\n\n 架构风险较高时调用 \n发布决策前调用"
        )

        self.assertEqual(
            normalized,
            ["发布决策前调用", "架构风险较高时调用"],
        )

    def test_legacy_persona_remains_a_description_fallback(self) -> None:
        profile = member_profiles.normalized_member_profile(
            {"name": "Legacy", "persona": "旧能力说明"}
        )

        self.assertEqual(profile["description"], "旧能力说明")
        self.assertEqual(profile["instructions"], "")
        self.assertEqual(profile["callConditions"], [])
        self.assertEqual(profile["profilePresetId"], "custom")
        self.assertEqual(profile["profileRevision"], 1)

    def test_work_prompt_renders_responsibility_method_and_call_conditions(self) -> None:
        member = {
            "name": "审查帮手",
            "description": "检查不可验证假设。",
            "instructions": "按严重程度列出问题，再给修正建议。",
            "callConditions": ["发布决策前", "失败代价较高时"],
        }

        rendered = member_profiles.member_work_prompt(member)

        self.assertIn("职责：检查不可验证假设。", rendered)
        self.assertIn("工作方式：按严重程度列出问题，再给修正建议。", rendered)
        self.assertIn("适合介入：发布决策前；失败代价较高时", rendered)

    def test_discussion_and_delegation_prompts_use_structured_profile(self) -> None:
        member = {
            "id": "reviewer",
            "name": "审查帮手",
            "description": "检查结论中的遗漏和风险。",
            "instructions": "先列可复现问题，再说明影响。",
            "callConditions": ["重要交付前"],
        }

        speaker = _speaker_system(member, "检查方案", [member])
        worker = _worker_system(member, "交付方案")
        discussion_roster = _participants_roster([member])
        delegation_roster = _workers_roster([member])

        for prompt in (speaker, worker):
            self.assertIn("职责：检查结论中的遗漏和风险。", prompt)
            self.assertIn("工作方式：先列可复现问题，再说明影响。", prompt)
            self.assertIn("适合介入：重要交付前", prompt)
            self.assertIn("不要扮演独立人格", prompt)
        for roster in (discussion_roster, delegation_roster):
            self.assertIn("检查结论中的遗漏和风险。", roster)
            self.assertIn("适合介入：重要交付前", roster)


if __name__ == "__main__":
    unittest.main()
