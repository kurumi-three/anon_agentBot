from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from personai.growth import (
    create_skill_candidate,
    decide_skill_candidate,
    growth_counts,
    list_reflections,
    list_skill_candidates,
    load_profile,
    mark_reflection_reviewed,
    record_task_outcome,
)


class GrowthStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        self.data_dir = Path(self._tmp.name)
        self.store_path = self.data_dir / "growth" / "growth-profile.json"

    def tearDown(self) -> None:
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def test_missing_or_corrupt_store_returns_empty_profile(self) -> None:
        profile = load_profile()
        self.assertEqual(profile["version"], 1)
        self.assertEqual(profile["reflections"], [])
        self.assertEqual(profile["skillCandidates"], [])

        self.store_path.parent.mkdir(parents=True)
        self.store_path.write_text("{broken", encoding="utf-8")
        self.assertEqual(load_profile()["reflections"], [])

    def test_record_task_outcome_updates_stats_and_is_atomic(self) -> None:
        entry = record_task_outcome(
            "task-1",
            title="Review login",
            goal="Find regression risk",
            outcome="done",
            result="All checks passed",
            member_ids=["coder", "reviewer", "coder"],
        )
        self.assertIsNotNone(entry)
        self.assertEqual(entry["reviewStatus"], "pending")
        self.assertEqual(entry["memberIds"], ["coder", "reviewer"])

        profile = load_profile()
        self.assertEqual(profile["stats"]["tasksCompleted"], 1)
        self.assertEqual(profile["stats"]["tasksFailed"], 0)
        self.assertEqual(growth_counts()["pendingReflections"], 1)
        self.assertFalse(self.store_path.with_suffix(".json.tmp").exists())

    def test_exact_duplicate_outcome_is_not_recorded_twice(self) -> None:
        first = record_task_outcome("task-1", outcome="error", result="timeout")
        second = record_task_outcome("task-1", outcome="error", result="timeout")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(list_reflections()), 1)
        self.assertEqual(load_profile()["stats"]["tasksFailed"], 1)

    def test_new_attempt_with_different_result_is_kept(self) -> None:
        record_task_outcome("task-1", outcome="error", result="timeout")
        record_task_outcome("task-1", outcome="done", result="recovered")
        self.assertEqual(len(list_reflections()), 2)
        counts = growth_counts()
        self.assertEqual(counts["tasksCompleted"], 1)
        self.assertEqual(counts["tasksFailed"], 1)

    def test_reflection_can_be_marked_reviewed(self) -> None:
        entry = record_task_outcome("task-1", outcome="done", result="ok")
        self.assertTrue(mark_reflection_reviewed(entry["id"], "useful pattern"))
        reviewed = list_reflections(status="reviewed")
        self.assertEqual(len(reviewed), 1)
        self.assertEqual(reviewed[0]["reviewNote"], "useful pattern")
        self.assertFalse(mark_reflection_reviewed("missing"))

    def test_skill_candidate_requires_explicit_decision(self) -> None:
        reflection = record_task_outcome("task-1", outcome="done", result="ok")
        candidate = create_skill_candidate(
            "Login regression review",
            "Run focused authentication checks before release.",
            evidence_reflection_ids=[reflection["id"]],
        )
        self.assertEqual(candidate["status"], "pending")
        self.assertEqual(growth_counts()["approvedSkills"], 0)

        self.assertTrue(
            decide_skill_candidate(candidate["id"], "approved", "reviewed by user")
        )
        approved = list_skill_candidates(status="approved")
        self.assertEqual(len(approved), 1)
        profile = load_profile()
        self.assertEqual(len(profile["approvals"]), 1)
        self.assertEqual(profile["approvals"][0]["decision"], "approved")
        self.assertEqual(profile["stats"]["approvedSkills"], 1)
        self.assertFalse(decide_skill_candidate(candidate["id"], "rejected"))

    def test_pending_skill_name_is_deduplicated(self) -> None:
        first = create_skill_candidate("Release Check", "Run tests")
        second = create_skill_candidate("release check", "Different description")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(list_skill_candidates(status="pending")), 1)

    def test_invalid_inputs_are_rejected(self) -> None:
        self.assertIsNone(record_task_outcome("", outcome="done"))
        self.assertIsNone(record_task_outcome("task", outcome="running"))
        self.assertIsNone(create_skill_candidate("", "description"))
        self.assertFalse(decide_skill_candidate("missing", "maybe"))


if __name__ == "__main__":
    unittest.main()
