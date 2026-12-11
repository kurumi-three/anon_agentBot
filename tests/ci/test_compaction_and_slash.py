"""Unit tests for context compaction boundaries and workspace slash commands."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from unittest.mock import patch

from personai.agent.compaction import _old_prefix_ends
from personai.agent import conversation, history_window
from personai.agent.runtime import AgentRuntimeError, RuntimeRequest
from personai.workspace.slash_commands import slash_commands


class CompactionAndSlashTests(unittest.TestCase):
    def test_compaction_prefix_keeps_recent_completed_turns(self) -> None:
        rows = []
        for idx in range(1, 7):
            turn_id = f"t{idx}"
            rows.append({"turn_id": turn_id, "turn_status": "completed", "role": "user", "content": f"u{idx}"})
            rows.append({"turn_id": turn_id, "turn_status": "completed", "role": "assistant", "content": f"a{idx}"})
        # Active turn at the tail
        rows.append({"turn_id": "t7", "turn_status": "running", "role": "user", "content": "current"})

        # t1 and t2 can end a prefix. t3 through t6 stay in the request.
        self.assertEqual(_old_prefix_ends(rows, "t7"), [2, 4])
        self.assertEqual(_old_prefix_ends(rows, "t999"), [])

    def test_slash_commands_catalog_builtin_and_custom_templates(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-slash-") as tmp:
            data_dir = Path(tmp)

            # Empty directory still exposes built-in /review
            catalog = slash_commands(data_dir, "")
            self.assertEqual(catalog["kind"], "catalog")
            self.assertEqual(catalog["names"], ["review"])

            review = slash_commands(data_dir, "review")
            self.assertEqual(review["kind"], "template")
            self.assertIn("$ARGUMENTS", review["body"])

            # Reserved command names are never treated as user templates
            self.assertEqual(slash_commands(data_dir, "help")["kind"], "unknown")
            self.assertEqual(slash_commands(data_dir, "status")["kind"], "unknown")

            # Custom markdown template
            folder = data_dir / "slash-commands"
            folder.mkdir()
            (folder / "summarize-diff.md").write_text("Summarize changes: $ARGUMENTS\n", encoding="utf-8")
            (folder / "empty.md").write_text("   \n", encoding="utf-8")

            updated_catalog = slash_commands(data_dir, "")
            self.assertIn("summarize-diff", updated_catalog["names"])

            custom = slash_commands(data_dir, "summarize-diff")
            self.assertEqual(custom, {"kind": "template", "body": "Summarize changes: $ARGUMENTS"})
            self.assertEqual(slash_commands(data_dir, "empty")["kind"], "error")

    def test_runtime_request_requires_explicit_context_builder(self) -> None:
        request = RuntimeRequest(
            session_id="s-ci",
            turn_id="t-ci",
            target={},
            messages=[{"role": "user", "content": "hi"}],
        )
        with self.assertRaises(AgentRuntimeError):
            request.prepare_context()

        called = []
        built = request.__class__(
            session_id="s-ci",
            turn_id="t-ci",
            target={},
            messages=[{"role": "user", "content": "hi"}],
            context_builder=lambda req, msgs, **kw: called.append((req.session_id, msgs)) or "prepared",
        )
        self.assertEqual(built.prepare_context(), "prepared")
        self.assertEqual(called, [("s-ci", None)])

    def test_history_window_and_conversation_reexports_stay_consistent(self) -> None:
        msgs = [
            {"role": "user", "content": "u0"},
            {"role": "assistant", "content": "a0"},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "u2"},
        ]
        with patch("personai.config.load_app_config", return_value={"chatHistoryMaxMessages": 2}):
            self.assertEqual(history_window.history_limit(), 2)
            self.assertEqual(history_window.tail_history(msgs), [{"role": "user", "content": "u2"}])
        with patch.object(conversation, "load_app_config", return_value={"chatHistoryMaxMessages": 3}):
            self.assertEqual(conversation.tail_history(msgs), msgs[-3:])
        self.assertTrue(history_window.is_group_profile({"channel": "qq", "groupId": "123"}))
        self.assertIs(conversation.is_group_profile, history_window.is_group_profile)


if __name__ == "__main__":
    unittest.main()
