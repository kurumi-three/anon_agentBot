"""Unit tests for unified JSON schema versioning and forward-safe migrations."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from personai.common import json_schema, settings_store
from personai.config import load_app_config


class JsonSchemaTests(unittest.TestCase):
    def test_read_schema_version_ignores_booleans_and_invalid_values(self) -> None:
        self.assertEqual(json_schema.read_schema_version({}), 0)
        self.assertEqual(json_schema.read_schema_version({"schemaVersion": True}), 0)
        self.assertEqual(json_schema.read_schema_version({"schemaVersion": 0}), 0)
        self.assertEqual(json_schema.read_schema_version({"schemaVersion": "1"}), 0)
        self.assertEqual(json_schema.read_schema_version({"schemaVersion": 2}), 2)

    def test_ordered_chain_migration_preserves_unknown_fields(self) -> None:
        def _v0_to_v1(doc: dict) -> dict:
            if "legacyFlag" in doc and "modernFlag" not in doc:
                doc["modernFlag"] = bool(doc.pop("legacyFlag"))
            return doc

        def _v1_to_v2(doc: dict) -> dict:
            nested = dict(doc.get("nested") or {})
            nested.setdefault("mode", "safe")
            doc["nested"] = nested
            return doc

        registry = {
            "sample.json": json_schema.SchemaSpec(
                name="sample.json",
                current_version=2,
                migrations=(
                    json_schema.SchemaMigration(0, 1, "rename legacyFlag", _v0_to_v1),
                    json_schema.SchemaMigration(1, 2, "add nested.mode", _v1_to_v2),
                ),
            )
        }
        original = {"legacyFlag": 1, "customExtra": {"keep": True}}
        migrated, report = json_schema.migrate_document("sample.json", original, registry=registry)

        self.assertEqual(original, {"legacyFlag": 1, "customExtra": {"keep": True}})
        self.assertEqual(migrated["schemaVersion"], 2)
        self.assertTrue(migrated["modernFlag"])
        self.assertNotIn("legacyFlag", migrated)
        self.assertEqual(migrated["nested"]["mode"], "safe")
        self.assertEqual(migrated["customExtra"], {"keep": True})
        self.assertEqual(report.original_version, 0)
        self.assertEqual(report.resulting_version, 2)
        self.assertEqual(report.applied_steps, ("rename legacyFlag", "add nested.mode"))
        self.assertFalse(report.newer_than_supported)

    def test_older_writer_preserves_newer_schema_version_and_unknown_fields(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-schema-") as tmp:
            path = Path(tmp) / "app-config.json"
            future_doc = {
                "schemaVersion": 9,
                "voiceEnabled": True,
                "futureTopField": {"enabled": True, "threshold": 42},
                "tools": {
                    "maxRounds": 8,
                    "futureToolOption": "strict",
                },
            }
            path.write_text(json.dumps(future_doc, ensure_ascii=False), encoding="utf-8")

            # Simulate an older binary writing back only the fields it knows about.
            written = json_schema.write_versioned_json(
                path,
                "app-config.json",
                {
                    "voiceEnabled": False,
                    "tools": {"maxRounds": 6},
                },
            )
            on_disk = json.loads(path.read_text(encoding="utf-8"))

            self.assertEqual(written, on_disk)
            self.assertEqual(on_disk["schemaVersion"], 9)
            self.assertFalse(on_disk["voiceEnabled"])
            self.assertEqual(on_disk["futureTopField"], {"enabled": True, "threshold": 42})
            self.assertEqual(on_disk["tools"]["maxRounds"], 6)
            self.assertEqual(on_disk["tools"]["futureToolOption"], "strict")

    def test_explicit_allow_removals_drops_removed_known_key(self) -> None:
        existing = {
            "schemaVersion": 3,
            "selectedProviderId": "p_old",
            "futureFeature": True,
        }
        prepared = json_schema.prepare_for_write(
            "app-config.json",
            {"voiceEnabled": True},
            existing=existing,
            allow_removals=("selectedProviderId",),
        )
        self.assertEqual(prepared["schemaVersion"], 3)
        self.assertNotIn("selectedProviderId", prepared)
        self.assertTrue(prepared["futureFeature"])
        self.assertTrue(prepared["voiceEnabled"])

    def test_settings_store_and_diagnostics_round_trip(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-settings-") as tmp:
            with patch.dict(os.environ, {"PERSONAI_DATA_DIR": tmp}):
                self.assertEqual(load_app_config(), {})

                settings_store.save_app_config({"voiceEnabled": False})
                saved = load_app_config()
                self.assertEqual(saved["schemaVersion"], 1)
                self.assertFalse(saved["voiceEnabled"])

                settings_store.save_vision_settings({"enabled": True, "interval_seconds": 45})
                diag = json_schema.schema_diagnostics(tmp)
                self.assertEqual(diag["app-config.json"]["status"], "current")
                self.assertEqual(diag["app-config.json"]["diskVersion"], 1)
                self.assertEqual(diag["sidecar-config.json"]["status"], "current")
                self.assertEqual(diag["sidecar-config.json"]["diskVersion"], 1)


if __name__ == "__main__":
    unittest.main()
