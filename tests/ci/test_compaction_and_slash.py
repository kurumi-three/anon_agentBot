"""Unit tests for context compaction boundaries and workspace slash commands."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from personai.agent.compaction import _old_prefix_ends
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


if __name__ == "__main__":
    unittest.main()
