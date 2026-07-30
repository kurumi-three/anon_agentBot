"""Discussion member storage behavior tests."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from personai import members


class MembersStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name

    def tearDown(self) -> None:
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    @property
    def store_path(self) -> Path:
        return Path(self._tmp.name) / "discussion-members.json"

    def test_list_members_seeds_default_members_with_avatar_defaults(self) -> None:
        seeded = members.list_members()

        self.assertGreaterEqual(len(seeded), 3)
        for member in seeded:
            self.assertIn("id", member)
            self.assertIn("name", member)
            self.assertIn("tint", member)
            self.assertEqual(member["avatar"], {"kind": "placeholder", "path": ""})

    def test_old_member_records_are_backfilled_on_load(self) -> None:
        self.store_path.write_text(
            json.dumps(
                {
                    "members": [
                        {
                            "id": "legacy",
                            "name": "Legacy",
                            "persona": "Old record without avatar fields.",
                            "providerId": "",
                            "createdAt": "2026-01-01T00:00:00.000Z",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

        loaded = members.list_members()

        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["id"], "legacy")
        self.assertTrue(loaded[0]["tint"])
        self.assertEqual(loaded[0]["avatar"], {"kind": "placeholder", "path": ""})
        self.assertEqual(loaded[0]["description"], "Old record without avatar fields.")
        self.assertEqual(loaded[0]["persona"], loaded[0]["description"])
        self.assertEqual(loaded[0]["instructions"], "")
        self.assertEqual(loaded[0]["callConditions"], [])
        self.assertEqual(loaded[0]["profilePresetId"], "custom")
        self.assertEqual(loaded[0]["profileRevision"], 1)
        persisted = json.loads(self.store_path.read_text(encoding="utf-8"))
        self.assertEqual(persisted["members"][0]["description"], loaded[0]["description"])

    def test_add_member_normalizes_invalid_avatar(self) -> None:
        created = members.add_member(
            "Reviewer",
            "Checks risky assumptions.",
            avatar={"kind": "unknown", "path": 123},
        )

        self.assertEqual(created["avatar"], {"kind": "placeholder", "path": ""})
        self.assertEqual(members.get_member(created["id"])["avatar"], {"kind": "placeholder", "path": ""})

    def test_spritesheet_avatar_grid_is_preserved(self) -> None:
        created = members.add_member(
            "Animator",
            "Uses a custom sprite sheet.",
            avatar={
                "kind": "spritesheet",
                "path": "E:/assets/member.webp",
                "grid": {"columns": 4, "rows": 2},
            },
        )

        loaded = members.get_member(created["id"])

        self.assertEqual(loaded["avatar"]["kind"], "spritesheet")
        self.assertEqual(loaded["avatar"]["path"], "E:/assets/member.webp")
        self.assertEqual(loaded["avatar"]["grid"], {"columns": 4, "rows": 2})

    def test_blank_member_name_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            members.add_member(" ", "No name.")

    def test_add_member_stores_structured_work_profile(self) -> None:
        created = members.add_member(
            "Release reviewer",
            description="Checks release risks.",
            instructions="List blocking issues first.",
            call_conditions="Before release\nHigh-risk change\nBefore release",
            profile_preset_id="custom",
        )

        self.assertEqual(created["description"], "Checks release risks.")
        self.assertEqual(created["persona"], created["description"])
        self.assertEqual(created["instructions"], "List blocking issues first.")
        self.assertEqual(
            created["callConditions"],
            ["Before release", "High-risk change"],
        )
        self.assertEqual(created["profilePresetId"], "custom")
        self.assertEqual(created["profileRevision"], 1)

    def test_manual_profile_update_becomes_custom_and_increments_revision(self) -> None:
        created = members.add_member("Planner", profile_preset_id="planning")

        updated = members.update_member(
            created["id"],
            instructions="Use a project-specific decision matrix.",
        )
        loaded = members.get_member(created["id"])

        self.assertTrue(updated)
        self.assertEqual(loaded["instructions"], "Use a project-specific decision matrix.")
        self.assertEqual(loaded["profilePresetId"], "custom")
        self.assertEqual(loaded["profileRevision"], 2)

    def test_selecting_builtin_preset_applies_its_complete_profile(self) -> None:
        created = members.add_member(
            "Custom helper",
            description="Old responsibility",
            instructions="Old method",
            call_conditions=["Old condition"],
            profile_preset_id="custom",
        )

        members.update_member(created["id"], profile_preset_id="review")
        loaded = members.get_member(created["id"])

        self.assertEqual(loaded["profilePresetId"], "review")
        self.assertIn("遗漏", loaded["description"])
        self.assertIn("严重程度", loaded["instructions"])
        self.assertTrue(loaded["callConditions"])
        self.assertEqual(loaded["persona"], loaded["description"])
        self.assertEqual(loaded["profileRevision"], 2)


if __name__ == "__main__":
    unittest.main()
