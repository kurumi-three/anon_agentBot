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


if __name__ == "__main__":
    unittest.main()
