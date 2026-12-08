"""Application-owned health sampling. Status callbacks perform no network IO."""
from __future__ import annotations

import threading
from collections.abc import Callable

from personai.common.event_bus import EventBus

from personai.common.health import HealthReport, IncidentTracker
from personai.common.log import get_logger

_log = get_logger("services.health")


class HealthMonitor:
    def __init__(self, cards: Callable[[], list[dict]], events: EventBus,
                 *, tracker: IncidentTracker | None = None, interval: float = 5.0):
        self._cards = cards
        self._events = events
        self._tracker = tracker if tracker is not None else IncidentTracker()
        self._interval = interval
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None

    def start(self) -> bool:
        with self._lock:
            if self._stop.is_set():
                return False
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="service-health", daemon=True)
                self._thread.start()
            return True

    def _run(self) -> None:
        while not self._stop.is_set():
            self.sample()
            self._stop.wait(self._interval)

    def sample(self) -> None:
        try:
            reports = []
            for card in self._cards():
                health = card.get("health")
                if not isinstance(health, dict):
                    continue
                reports.append(HealthReport(
                    source=card["owner"] + "/" + card["page"], state=health.get("state", "unknown"),
                    title=card["title"], incident_key=str(health.get("incidentKey", "connection"))[:100],
                    severity="error" if health.get("severity") == "error" else "warning",
                    message=str(health.get("message") or "服务状态需要检查")[:240],
                    action_page=card["page"], delay_seconds=0.0 if health.get("immediate") is True else 30.0))
        except Exception:
            _log.warning("健康状态采样失败", exc_info=True)
            self._tracker.mark_stale()
            return
        with self._lock:
            if self._stop.is_set():
                return
            for incident in self._tracker.update(reports):
                self._events.publish("service.health.changed", {"incident": incident}, source="health")

    def snapshot(self) -> dict:
        return self._tracker.snapshot()

    def stop(self) -> bool:
        with self._lock:
            self._stop.set()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        return thread is None or not thread.is_alive()
