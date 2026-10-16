"""Thread-safe structured event bus shared by desktop and future servers."""
from __future__ import annotations

import threading
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable, Optional


Event = dict[str, Any]
EventCallback = Callable[[Event], None]


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class EventBus:
    """In-process event stream with bounded history and safe subscriptions."""

    def __init__(self, history_limit: int = 500) -> None:
        self._history: deque[Event] = deque(maxlen=max(1, int(history_limit)))
        self._subscribers: dict[str, tuple[EventCallback, Optional[set[str]]]] = {}
        self._lock = threading.RLock()

    def publish(
        self,
        event_type: str,
        payload: Optional[dict[str, Any]] = None,
        *,
        source: str = "personai",
    ) -> Event:
        event_type = str(event_type or "").strip()
        if not event_type:
            raise ValueError("event_type must not be empty")
        event: Event = {
            "id": f"event-{uuid.uuid4().hex[:16]}",
            "type": event_type,
            "source": str(source or "personai"),
            "timestamp": _now_iso(),
            "payload": dict(payload or {}),
        }
        with self._lock:
            self._history.append(event)
            subscribers = list(self._subscribers.values())

        for callback, event_types in subscribers:
            if event_types is not None and event_type not in event_types:
                continue
            try:
                callback(dict(event))
            except Exception:
                # A UI or network subscriber must never break task execution.
                continue
        return dict(event)

    def subscribe(
        self,
        callback: EventCallback,
        *,
        event_types: Optional[set[str]] = None,
    ) -> Callable[[], None]:
        if not callable(callback):
            raise TypeError("callback must be callable")
        token = f"subscriber-{uuid.uuid4().hex}"
        normalized_types = (
            {str(item).strip() for item in event_types if str(item).strip()}
            if event_types is not None
            else None
        )
        with self._lock:
            self._subscribers[token] = (callback, normalized_types)

        def unsubscribe() -> None:
            with self._lock:
                self._subscribers.pop(token, None)

        return unsubscribe

    def recent(
        self,
        *,
        limit: int = 100,
        event_type: Optional[str] = None,
        after_id: Optional[str] = None,
    ) -> list[Event]:
        with self._lock:
            entries = list(self._history)

        if after_id:
            index = next(
                (i for i, item in enumerate(entries) if item.get("id") == after_id),
                None,
            )
            if index is not None:
                entries = entries[index + 1 :]
        if event_type:
            entries = [item for item in entries if item.get("type") == event_type]
        safe_limit = max(0, int(limit))
        if safe_limit == 0:
            return []
        return [dict(item) for item in entries[-safe_limit:]]

    def clear_history(self) -> None:
        with self._lock:
            self._history.clear()

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)


_default_bus = EventBus()


def get_event_bus() -> EventBus:
    return _default_bus


def publish(
    event_type: str,
    payload: Optional[dict[str, Any]] = None,
    *,
    source: str = "personai",
) -> Event:
    return _default_bus.publish(event_type, payload, source=source)


def subscribe(
    callback: EventCallback,
    *,
    event_types: Optional[set[str]] = None,
) -> Callable[[], None]:
    return _default_bus.subscribe(callback, event_types=event_types)


def recent_events(
    *,
    limit: int = 100,
    event_type: Optional[str] = None,
    after_id: Optional[str] = None,
) -> list[Event]:
    return _default_bus.recent(
        limit=limit,
        event_type=event_type,
        after_id=after_id,
    )
