"""Best-effort delivery of explicitly approved public task events."""
from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable

from personai.common.event_bus import EventBus
from .package import EVENT_TYPES


class PluginEventSubscriptions:
    def __init__(self, deliver: Callable[[str, str, dict], str]):
        self._deliver = deliver
        self._lock = threading.Lock()
        self._routes: dict[str, tuple[str, frozenset[str]]] = {}
        self._pending: deque[tuple[str, str, dict]] = deque()
        self._status: dict[str, dict] = {}
        self._unsubscribe: Callable | None = None
        self._worker: threading.Thread | None = None

    def start(self, bus: EventBus) -> None:
        with self._lock:
            if self._unsubscribe is None:
                self._unsubscribe = bus.subscribe(self._receive, event_types=set(EVENT_TYPES))

    def configure(self, records: dict) -> None:
        routes = {
            key: (row["generation"], frozenset(row["manifest"]["eventSubscriptions"]))
            for key, row in records.items() if row["enabled"] and row["manifest"].get("eventSubscriptions")
        }
        with self._lock:
            if routes == self._routes:
                return
            self._status = {k: v for k, v in self._status.items() if routes.get(k) == self._routes.get(k)}
            self._pending = deque(item for item in self._pending if routes.get(item[0]) == self._routes.get(item[0]))
            self._routes = routes

    def status(self, plugin_id: str) -> dict:
        with self._lock:
            return dict(self._status.get(plugin_id, {}))

    def _receive(self, raw: dict) -> None:
        if raw["source"] != "agent_host":
            return
        event = {k: raw[k] for k in ("id", "type", "timestamp")}
        if event["type"] == "agent.runtime.finished":
            status = raw["payload"].get("status")
            if status not in ("completed", "failed", "cancelled", "interrupted"):
                return
            event["status"] = status
        with self._lock:
            if self._unsubscribe is None:
                return
            for plugin_id, (generation, topics) in self._routes.items():
                if event["type"] not in topics:
                    continue
                info = self._status.setdefault(plugin_id, {"dropped": 0})
                if len(self._pending) >= 64:
                    info["dropped"] += 1
                    continue
                self._pending.append((plugin_id, generation, event))
            if self._pending and self._worker is None:
                self._worker = threading.Thread(target=self._drain, name="plugin-events", daemon=True)
                self._worker.start()

    def _drain(self) -> None:
        while True:
            with self._lock:
                if not self._pending:
                    self._worker = None
                    return
                plugin_id, generation, event = self._pending.popleft()
            try:
                message = self._deliver(plugin_id, generation, event)
                ok = True
            except Exception:
                # Transport errors can contain URLs, payloads or credentials.
                message = "投递失败，请检查插件服务地址、凭据和运行状态。"
                ok = False
            with self._lock:
                route = self._routes.get(plugin_id)
                if route and route[0] == generation:
                    self._status[plugin_id].update(text=message, ok=ok, timestamp=event["timestamp"])

    def stop(self) -> threading.Thread | None:
        with self._lock:
            if self._unsubscribe:
                self._unsubscribe()
                self._unsubscribe = None
            self._pending.clear()
            self._routes.clear()
            self._status.clear()
            return self._worker
