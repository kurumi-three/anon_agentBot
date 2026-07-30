"""Layered main-pet role prompts and final-delivery integration tests."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from personai.delegation import _aggregator_system, _worker_system
from personai.discussion import _speaker_system, _summary_system
from personai.prompt_builder import (
    build_delivery_system_prompt,
    build_role_system_prompt,
)
from personai.role_loader import (
    DEFAULT_ROLE,
    LoadedRole,
    RoleCard,
    RolePromptLayers,
    load_role,
    load_role_by_mode,
)


def _raw_role(role_id: str = "test-role") -> dict:
    return {
        "id": role_id,
        "name": "Test Role",
        "archetype": "Test Archetype",
        "positioning": "Test Positioning",
        "tone": "Test Tone",
        "personality": ["Test Personality"],
        "abilities": ["Test Ability"],
        "rules": ["Test Rule"],
        "avatarSignals": {},
    }


def _write_card(root: Path, role_id: str = "test-role") -> Path:
    roles = root / "roles"
    roles.mkdir(exist_ok=True)
    (roles / f"{role_id}.json").write_text(
        json.dumps(_raw_role(role_id), ensure_ascii=False),
        "utf-8",
    )
    return roles


def _loaded_role(*, style: str = "UNIFIED_STYLE") -> LoadedRole:
    card = RoleCard(
        id="test-role",
        name="Test Role",
        archetype="Test Archetype",
        positioning="Test Positioning",
        tone="Test Tone",
        personality=["Test Personality"],
        abilities=["Test Ability"],
        rules=["Test Rule"],
        avatar_signals={},
    )
    return LoadedRole(
        card=card,
        prompt="LEGACY_SENTINEL",
        layers=RolePromptLayers(
            system="SYSTEM_SENTINEL",
            identity="IDENTITY_SENTINEL",
            soul="SOUL_SENTINEL",
            style=style,
        ),
    )


class RoleLoaderLayerTest(unittest.TestCase):
    def test_loads_unique_style_and_ignores_legacy_card_mode_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            roles = _write_card(root)
            layer_dir = roles / "test-role"
            layer_dir.mkdir()
            (roles / "test-role.prompt.md").write_text("LEGACY_FILE", "utf-8")
            (layer_dir / "system.md").write_text("SYSTEM_FILE", "utf-8")
            (layer_dir / "identity.md").write_text("IDENTITY_FILE", "utf-8")
            (layer_dir / "soul.md").write_text("SOUL_FILE", "utf-8")
            (layer_dir / "style.md").write_text("UNIFIED_STYLE_FILE", "utf-8")

            with patch("personai.role_loader.get_app_root", return_value=root):
                role = load_role("test-role")

        self.assertEqual(role.prompt, "LEGACY_FILE")
        self.assertEqual(role.layers.system, "SYSTEM_FILE")
        self.assertEqual(role.layers.identity, "IDENTITY_FILE")
        self.assertEqual(role.layers.soul, "SOUL_FILE")
        self.assertEqual(role.layers.style, "UNIFIED_STYLE_FILE")
        self.assertFalse(hasattr(role.card, "default_style"))
        self.assertFalse(hasattr(role.card, "mode_styles"))
        self.assertNotIn("LEGACY_FILE", build_role_system_prompt(role))

    def test_style_file_has_priority_over_legacy_styles_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            roles = _write_card(root)
            layer_dir = roles / "test-role"
            styles = layer_dir / "styles"
            styles.mkdir(parents=True)
            (layer_dir / "style.md").write_text("DIRECT_STYLE", "utf-8")
            (styles / "default.md").write_text("LEGACY_DEFAULT", "utf-8")
            (styles / "focused.md").write_text("LEGACY_FOCUSED", "utf-8")

            with patch("personai.role_loader.get_app_root", return_value=root):
                role = load_role("test-role")

        self.assertEqual(role.layers.style, "DIRECT_STYLE")

    def test_legacy_style_fallback_is_deterministic(self) -> None:
        cases = [
            (
                {
                    "default.md": "DEFAULT_STYLE",
                    "focused.md": "FOCUSED_STYLE",
                    "alpha.md": "ALPHA_STYLE",
                },
                "DEFAULT_STYLE",
            ),
            (
                {
                    "focused.md": "FOCUSED_STYLE",
                    "alpha.md": "ALPHA_STYLE",
                },
                "FOCUSED_STYLE",
            ),
            (
                {
                    "zeta.md": "ZETA_STYLE",
                    "alpha.md": "ALPHA_STYLE",
                },
                "ALPHA_STYLE",
            ),
        ]
        for files, expected in cases:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                roles = _write_card(root)
                styles = roles / "test-role" / "styles"
                styles.mkdir(parents=True)
                for name, content in files.items():
                    (styles / name).write_text(content, "utf-8")

                with patch("personai.role_loader.get_app_root", return_value=root):
                    role = load_role("test-role")

                self.assertEqual(role.layers.style, expected)

    def test_legacy_prompt_remains_a_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            roles = _write_card(root)
            (roles / "test-role.prompt.md").write_text(
                "LEGACY_ONLY",
                "utf-8",
            )

            with patch("personai.role_loader.get_app_root", return_value=root):
                role = load_role("test-role")

        self.assertFalse(role.layers.has_content())
        self.assertEqual(role.prompt, "LEGACY_ONLY")
        self.assertIn("LEGACY_ONLY", build_role_system_prompt(role))

    def test_legacy_mode_entry_always_loads_the_default_role(self) -> None:
        expected = _loaded_role()
        with patch("personai.role_loader.load_role", return_value=expected) as loader:
            first = load_role_by_mode("legacy-a")
            second = load_role_by_mode("legacy-b")

        self.assertIs(first, expected)
        self.assertIs(second, expected)
        self.assertEqual(loader.call_args_list[0].args, (DEFAULT_ROLE,))
        self.assertEqual(loader.call_args_list[1].args, (DEFAULT_ROLE,))


class LayeredPromptBuilderTest(unittest.TestCase):
    def test_default_role_uses_single_layered_persona(self) -> None:
        role = load_role("personal-work-partner")
        prompt = build_role_system_prompt(role)

        self.assertTrue(role.layers.has_content())
        self.assertTrue(role.layers.style)
        self.assertIn("唯一主桌宠", prompt)
        self.assertIn("## Style：统一表达方式", prompt)
        self.assertIn("先回应用户当前最在意的内容", prompt)
        self.assertTrue(role.prompt)
        self.assertNotIn(role.prompt, prompt)

    def test_layer_order_and_unique_style_exclude_legacy_prompt(self) -> None:
        prompt = build_role_system_prompt(_loaded_role())

        self.assertLess(prompt.index("SYSTEM_SENTINEL"), prompt.index("IDENTITY_SENTINEL"))
        self.assertLess(prompt.index("IDENTITY_SENTINEL"), prompt.index("SOUL_SENTINEL"))
        self.assertLess(prompt.index("SOUL_SENTINEL"), prompt.index("UNIFIED_STYLE"))
        self.assertNotIn("LEGACY_SENTINEL", prompt)

    def test_delivery_prompt_uses_main_role_soul_and_phase_contract(self) -> None:
        discussion = build_delivery_system_prompt(
            "Review the plan",
            "discussion",
            role=_loaded_role(),
        )
        delegation = build_delivery_system_prompt(
            "Ship the result",
            "delegation",
            role=_loaded_role(),
        )

        for prompt_text in (discussion, delegation):
            self.assertIn("SOUL_SENTINEL", prompt_text)
            self.assertIn("UNIFIED_STYLE", prompt_text)
            self.assertIn("主桌宠最终交付", prompt_text)
            self.assertNotIn("LEGACY_SENTINEL", prompt_text)
        self.assertIn("多位能力帮手", discussion)
        self.assertIn("子任务整合", delegation)

    def test_discussion_and_delegation_use_persona_only_at_convergence(
        self,
    ) -> None:
        member = {
            "id": "helper",
            "name": "Helper",
            "description": "Review evidence.",
            "instructions": "List concrete gaps.",
            "callConditions": ["Before delivery"],
        }
        with patch(
            "personai.discussion.build_delivery_system_prompt",
            return_value="DISCUSSION_DELIVERY",
        ) as discussion_builder:
            summary = _summary_system("Topic", [member])
        with patch(
            "personai.delegation.build_delivery_system_prompt",
            return_value="DELEGATION_DELIVERY",
        ) as delegation_builder:
            aggregate = _aggregator_system("Task")

        self.assertIn("DISCUSSION_DELIVERY", summary)
        self.assertIn("DELEGATION_DELIVERY", aggregate)
        discussion_builder.assert_called_once_with("Topic", "discussion")
        delegation_builder.assert_called_once_with("Task", "delegation")

        helper_prompts = (
            _speaker_system(member, "Topic", [member]),
            _worker_system(member, "Task"),
        )
        for prompt_text in helper_prompts:
            self.assertNotIn("主桌宠最终交付", prompt_text)
            self.assertNotIn("稳定人格与关系", prompt_text)
            self.assertNotIn("SOUL_SENTINEL", prompt_text)


if __name__ == "__main__":
    unittest.main()
