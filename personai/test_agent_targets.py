from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from personai import members
from personai.agent.targets import AgentTargetCatalog


class AgentTargetCatalogTest(unittest.TestCase):
    def test_pet_target_needs_no_members_and_survives_role_rename(self) -> None:
        from personai.assistant_identity import ASSISTANT_TARGET_ID

        role = SimpleNamespace(card=SimpleNamespace(name="My Pet", id="my-role"))
        with (
            patch.object(members, "list_members", side_effect=AssertionError("must not seed helpers")),
            patch("personai.assistant_identity.load_default_role", return_value=role),
        ):
            targets = self.catalog.list_targets()
            self.assertEqual(len(targets), 1)
            self.assertEqual(targets[0]["id"], ASSISTANT_TARGET_ID)
            self.assertEqual(targets[0]["name"], "My Pet")
            self.assertEqual(targets[0]["providerId"], "")
            role.card.name = "Renamed Pet"
            self.assertEqual(self.catalog.get_target(ASSISTANT_TARGET_ID)["name"], "Renamed Pet")
        self.assertFalse((Path(self._tmp.name) / "discussion-members.json").exists())

    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        self.catalog = AgentTargetCatalog()

    def tearDown(self) -> None:
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def test_member_maps_to_stable_target_across_rename_and_provider_change(self) -> None:
        member = members.add_member("Builder", "Builds things.", "provider-a")
        original = self.catalog.resolve_target_for_member(member["id"])

        members.update_member(
            member["id"],
            name="Renamed Builder",
            provider_id="provider-b",
        )
        updated = self.catalog.resolve_target_for_member(member["id"])

        self.assertEqual(updated["id"], original["id"])
        self.assertEqual(updated["memberId"], member["id"])
        self.assertEqual(updated["name"], "Renamed Builder")
        self.assertEqual(updated["providerId"], "provider-b")
        self.assertNotIn("provider-b", updated["id"])

    def test_enabled_override_is_persistent_and_does_not_modify_member(self) -> None:
        member = members.add_member("Reviewer", "Reviews work.")
        target = self.catalog.resolve_target_for_member(member["id"])

        disabled = self.catalog.set_target_enabled(target["id"], False)
        reloaded = AgentTargetCatalog().get_target(target["id"])

        self.assertFalse(disabled["enabled"])
        self.assertFalse(reloaded["enabled"])
        self.assertNotIn("enabled", members.get_member(member["id"]))

    def test_list_targets_projects_provider_model_without_secrets(self) -> None:
        data_dir = Path(self._tmp.name)
        (data_dir / "model-providers.json").write_text(
            json.dumps(
                [
                    {
                        "id": "local",
                        "name": "Local",
                        "baseUrl": "http://127.0.0.1:8000/v1",
                        "apiKey": "secret",
                        "model": "test-model",
                        "enabled": True,
                    }
                ]
            ),
            encoding="utf-8",
        )
        member = members.add_member("Local pet", "Works locally.", "local")

        target = self.catalog.resolve_target_for_member(member["id"])

        self.assertEqual(target["runtimeKind"], "chat_api")
        self.assertEqual(target["defaultModel"], "test-model")
        self.assertTrue(target["capabilities"]["streaming"])
        self.assertEqual(target["description"], "Works locally.")
        self.assertEqual(target["persona"], target["description"])
        self.assertEqual(target["instructions"], "")
        self.assertEqual(target["callConditions"], [])
        self.assertEqual(target["profilePresetId"], "custom")
        self.assertEqual(target["profileRevision"], 1)
        self.assertNotIn("apiKey", target)
        self.assertNotIn("baseUrl", target)

    def test_unknown_ids_return_none(self) -> None:
        self.assertIsNone(self.catalog.get_target("missing"))
        self.assertIsNone(self.catalog.resolve_target_for_member("missing"))
        self.assertIsNone(self.catalog.set_target_enabled("missing", False))


if __name__ == "__main__":
    unittest.main()
