"""Fault confirmation and notification cursors shared by server and desktop."""
from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import re
import threading
import time
import uuid


@dataclass(frozen=True)
class HealthReport:
    source: str
    state: str
    title: str = ""
    incident_key: str = "connection"
    severity: str = "warning"
    message: str = ""
    action_page: str = "diagnostics"
    delay_seconds: float = 30.0


@dataclass
class _Incident:
    report: HealthReport
    id: str
    first_seen: str
    failed_since: float
    last_observed: str
    recovering_since: float | None = None
    confirmed: bool = False
    fresh: bool = True

    def record(self, state: str = "active") -> dict:
        return {"id": self.id, "source": self.report.source,
                "incidentKey": self.report.incident_key, "state": state,
                "title": self.report.title, "severity": self.report.severity,
                "message": self.report.message, "actionPage": self.report.action_page,
                "firstSeen": self.first_seen, "lastObservedAt": self.last_observed, "fresh": self.fresh}


class IncidentTracker:
    """Only explicit healthy samples resolve faults. Unknown samples keep them stale."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic, recovery_seconds: float = 15.0):
        self._clock = clock
        self._recovery_seconds = recovery_seconds
        self._entries: dict[str, _Incident] = {}
        self._recent: deque[dict] = deque(maxlen=32)
        self._checked_at = ""
        self._lock = threading.RLock()

    def update(self, reports: list[HealthReport]) -> list[dict]:
        with self._lock:
            now = self._clock()
            stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self._checked_at = stamp
            present = {report.source for report in reports}
            # Uninstalled or explicitly disabled sources retire silently.
            for source in set(self._entries) - present:
                del self._entries[source]
            changes = []
            for report in reports:
                entry = self._entries.get(report.source)
                if report.state == "inactive":
                    self._entries.pop(report.source, None)
                elif report.state == "healthy":
                    if entry is None:
                        continue
                    if not entry.confirmed:
                        del self._entries[report.source]
                        continue
                    entry.fresh = True
                    entry.last_observed = stamp
                    if entry.recovering_since is None:
                        entry.recovering_since = now
                    if now - entry.recovering_since >= self._recovery_seconds:
                        record = {**entry.record("resolved"), "resolvedAt": stamp}
                        self._recent.append(record)
                        changes.append(record)
                        del self._entries[report.source]
                elif report.state == "failed":
                    if entry is None:
                        entry = _Incident(report, uuid.uuid4().hex, stamp, now, stamp)
                        self._entries[report.source] = entry
                    entry.last_observed = stamp
                    entry.report = report
                    entry.fresh = True
                    entry.recovering_since = None
                    if not entry.confirmed and now - entry.failed_since >= report.delay_seconds:
                        entry.confirmed = True
                        changes.append(entry.record())
                elif entry is not None:
                    entry.fresh = False
                    entry.recovering_since = None
                    # Connecting/unknown samples do not erase the first failure.
                    # Confirmation still requires a subsequent failed sample.
            return changes

    def mark_stale(self) -> None:
        with self._lock:
            for entry in self._entries.values():
                entry.fresh = False
                entry.recovering_since = None

    def snapshot(self) -> dict:
        with self._lock:
            return {"checkedAt": self._checked_at,
                    "incidents": [entry.record() for entry in self._entries.values() if entry.confirmed],
                    "recent": [dict(item) for item in self._recent]}


def valid_health_snapshot(value: object) -> bool:
    if not isinstance(value, dict) or not isinstance(value.get("checkedAt"), str):
        return False
    for key, state in (("incidents", "active"), ("recent", "resolved")):
        rows = value.get(key)
        if not isinstance(rows, list) or len(rows) > 128:
            return False
        for row in rows:
            if (not isinstance(row, dict) or row.get("state") != state
                    or any(not isinstance(row.get(field), str) for field in
                           ("id", "source", "incidentKey", "title", "message", "actionPage", "firstSeen"))
                    or not isinstance(row.get("lastObservedAt", ""), str)
                    or len(row.get("lastObservedAt", "")) > 64
                    or not row["id"] or len(row["message"]) > 240
                    or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,120}", row["actionPage"])):
                return False
    return True


class IncidentCursor:
    """Notify current faults once and recoveries only for faults this viewer saw."""

    def __init__(self):
        self._seen: dict[str, str] = {}

    def consume(self, snapshot: dict) -> list[dict]:
        if not valid_health_snapshot(snapshot):
            return []
        changes = []
        records = snapshot["incidents"] + snapshot["recent"]
        for record in records:
            key, state = record["id"], record["state"]
            previous = self._seen.get(key)
            if previous == state:
                continue
            self._seen[key] = state
            if state == "active" or (state == "resolved" and previous == "active"):
                changes.append(dict(record))
        retained = {record["id"] for record in records}
        self._seen = {key: state for key, state in self._seen.items() if key in retained}
        return changes
