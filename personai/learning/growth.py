"""Persistent growth records for task reflection and reviewed skills.

This module deliberately does not train model weights or modify skills on its
own. It records task outcomes as reflection candidates, stores proposed skills,
and requires an explicit decision before a candidate becomes approved.

Storage: .personai/growth/growth-profile.json.
"""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from personai.config import atomic_write_json, get_personai_dir


SCHEMA_VERSION = 1
MAX_REFLECTIONS = 500
MAX_APPROVALS = 500
MAX_RESULT_LENGTH = 6000
MAX_TEXT_LENGTH = 2000
_OUTCOMES = {"done", "error"}
_DECISIONS = {"approved", "rejected"}
_save_lock = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _store_path() -> Path:
    return get_personai_dir() / "growth" / "growth-profile.json"


def _empty_profile() -> dict:
    return {
        "version": SCHEMA_VERSION,
        "reflections": [],
        "skillCandidates": [],
        "approvals": [],
        "stats": {
            "tasksCompleted": 0,
            "tasksFailed": 0,
            "approvedSkills": 0,
            "rejectedSkills": 0,
            "lastActivityAt": None,
        },
    }


def _clip(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "..."


def _clean_string_list(values: Optional[Iterable[Any]]) -> list[str]:
    out: list[str] = []
    for value in values or []:
        item = str(value or "").strip()
        if item and item not in out:
            out.append(item)
    return out


def _normalize(data: Any) -> dict:
    base = _empty_profile()
    if not isinstance(data, dict):
        return base

    for key in ("reflections", "skillCandidates", "approvals"):
        value = data.get(key)
        if isinstance(value, list):
            base[key] = [item for item in value if isinstance(item, dict)]

    stats = data.get("stats")
    if isinstance(stats, dict):
        normalized_stats = base["stats"]
        for key in ("tasksCompleted", "tasksFailed", "approvedSkills", "rejectedSkills"):
            value = stats.get(key)
            if isinstance(value, int) and value >= 0:
                normalized_stats[key] = value
        last_activity = stats.get("lastActivityAt")
        if last_activity is None or isinstance(last_activity, str):
            normalized_stats["lastActivityAt"] = last_activity

    version = data.get("version")
    if isinstance(version, int) and version > 0:
        base["version"] = version
    return base


def load_profile() -> dict:
    try:
        data = json.loads(_store_path().read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return _empty_profile()
    return _normalize(data)


def _save_unlocked(profile: dict) -> None:
    atomic_write_json(_store_path(), _normalize(profile))


def save_profile(profile: dict) -> None:
    with _save_lock:
        _save_unlocked(profile)


def record_task_outcome(
    task_id: str,
    *,
    title: str = "",
    goal: str = "",
    outcome: str,
    result: str = "",
    member_ids: Optional[Iterable[str]] = None,
    source: str = "workspace_task",
) -> Optional[dict]:
    """Record a completed task as a reflection candidate.

    Exact duplicate callbacks are ignored. A later run with a different result
    creates a new reflection so repeated attempts remain auditable.
    """
    task_id = str(task_id or "").strip()
    normalized_outcome = str(outcome or "").strip().lower()
    if not task_id or normalized_outcome not in _OUTCOMES:
        return None

    title_text = _clip(title, 240)
    goal_text = _clip(goal, MAX_TEXT_LENGTH)
    result_text = _clip(result, MAX_RESULT_LENGTH)
    members = _clean_string_list(member_ids)
    now = _now_iso()

    with _save_lock:
        profile = load_profile()
        reflections = profile["reflections"]
        for existing in reversed(reflections):
            if (
                existing.get("taskId") == task_id
                and existing.get("outcome") == normalized_outcome
                and existing.get("result") == result_text
            ):
                return dict(existing)

        entry = {
            "id": f"reflection-{uuid.uuid4().hex[:12]}",
            "taskId": task_id,
            "title": title_text,
            "goal": goal_text,
            "outcome": normalized_outcome,
            "result": result_text,
            "memberIds": members,
            "source": str(source or "workspace_task"),
            "reviewStatus": "pending",
            "reviewNote": "",
            "createdAt": now,
            "reviewedAt": None,
        }
        reflections.append(entry)
        del reflections[:-MAX_REFLECTIONS]

        stats = profile["stats"]
        stat_key = "tasksCompleted" if normalized_outcome == "done" else "tasksFailed"
        stats[stat_key] = int(stats.get(stat_key, 0)) + 1
        stats["lastActivityAt"] = now
        _save_unlocked(profile)
        return dict(entry)


def mark_reflection_reviewed(reflection_id: str, note: str = "") -> bool:
    reflection_id = str(reflection_id or "").strip()
    if not reflection_id:
        return False
    with _save_lock:
        profile = load_profile()
        for reflection in profile["reflections"]:
            if reflection.get("id") != reflection_id:
                continue
            reflection["reviewStatus"] = "reviewed"
            reflection["reviewNote"] = _clip(note, MAX_TEXT_LENGTH)
            reflection["reviewedAt"] = _now_iso()
            profile["stats"]["lastActivityAt"] = reflection["reviewedAt"]
            _save_unlocked(profile)
            return True
    return False


def create_skill_candidate(
    name: str,
    description: str,
    *,
    evidence_reflection_ids: Optional[Iterable[str]] = None,
    proposed_by: str = "system",
) -> Optional[dict]:
    """Create a pending skill proposal; never activates it automatically."""
    name_text = _clip(name, 160)
    description_text = _clip(description, MAX_TEXT_LENGTH)
    if not name_text or not description_text:
        return None

    with _save_lock:
        profile = load_profile()
        for existing in profile["skillCandidates"]:
            if (
                existing.get("status") == "pending"
                and str(existing.get("name", "")).casefold() == name_text.casefold()
            ):
                return dict(existing)

        now = _now_iso()
        entry = {
            "id": f"skill-{uuid.uuid4().hex[:12]}",
            "name": name_text,
            "description": description_text,
            "evidenceReflectionIds": _clean_string_list(evidence_reflection_ids),
            "proposedBy": str(proposed_by or "system"),
            "status": "pending",
            "decisionNote": "",
            "createdAt": now,
            "decidedAt": None,
        }
        profile["skillCandidates"].append(entry)
        profile["stats"]["lastActivityAt"] = now
        _save_unlocked(profile)
        return dict(entry)


def decide_skill_candidate(candidate_id: str, decision: str, note: str = "") -> bool:
    candidate_id = str(candidate_id or "").strip()
    normalized_decision = str(decision or "").strip().lower()
    if not candidate_id or normalized_decision not in _DECISIONS:
        return False

    with _save_lock:
        profile = load_profile()
        target = next(
            (item for item in profile["skillCandidates"] if item.get("id") == candidate_id),
            None,
        )
        if target is None or target.get("status") != "pending":
            return False

        now = _now_iso()
        target["status"] = normalized_decision
        target["decisionNote"] = _clip(note, MAX_TEXT_LENGTH)
        target["decidedAt"] = now

        approval = {
            "id": f"approval-{uuid.uuid4().hex[:12]}",
            "type": "skill_candidate",
            "targetId": candidate_id,
            "decision": normalized_decision,
            "note": _clip(note, MAX_TEXT_LENGTH),
            "createdAt": now,
        }
        profile["approvals"].append(approval)
        del profile["approvals"][:-MAX_APPROVALS]

        stat_key = "approvedSkills" if normalized_decision == "approved" else "rejectedSkills"
        profile["stats"][stat_key] = int(profile["stats"].get(stat_key, 0)) + 1
        profile["stats"]["lastActivityAt"] = now
        _save_unlocked(profile)
        return True


def list_reflections(*, status: Optional[str] = None) -> list[dict]:
    entries = load_profile()["reflections"]
    if status is None:
        return [dict(item) for item in entries]
    return [dict(item) for item in entries if item.get("reviewStatus") == status]


def list_skill_candidates(*, status: Optional[str] = None) -> list[dict]:
    entries = load_profile()["skillCandidates"]
    if status is None:
        return [dict(item) for item in entries]
    return [dict(item) for item in entries if item.get("status") == status]


def growth_counts() -> dict:
    profile = load_profile()
    return {
        "reflections": len(profile["reflections"]),
        "pendingReflections": sum(
            1 for item in profile["reflections"] if item.get("reviewStatus") == "pending"
        ),
        "skillCandidates": len(profile["skillCandidates"]),
        "pendingSkills": sum(
            1 for item in profile["skillCandidates"] if item.get("status") == "pending"
        ),
        "approvals": len(profile["approvals"]),
        **dict(profile["stats"]),
    }
