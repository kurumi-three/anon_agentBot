"""Bounded execution timing callbacks, independent of runtime and persistence."""
from __future__ import annotations

import logging
import time
import uuid
from contextlib import contextmanager
from typing import Callable, Iterator

_log = logging.getLogger(__name__)


def emit_execution_event(callback, event: dict) -> None:
    if callback is not None:
        try:
            callback(event)
        except Exception:
            # Diagnostics must never turn a completed side effect into a retry.
            _log.warning("Unable to record execution timing", exc_info=True)


@contextmanager
def timed_phase(callback, phase: str, *, should_stop: Callable[[], bool], **metadata) -> Iterator[dict]:
    """Measure one phase. The caller may set the terminal status on the yielded dict.

    Only internal phase names, counts and statuses belong in metadata. The store
    independently validates and allowlists these fields before persisting them.
    """
    if callback is None:
        yield {}
        return
    identity = {"span_id": uuid.uuid4().hex, "phase": phase, **metadata}
    outcome = {"status": "completed"}
    started = time.perf_counter()
    emit_execution_event(callback, {**identity, "event": "start"})
    try:
        yield outcome
    except BaseException:
        outcome["status"] = "failed"
        raise
    finally:
        status = "cancelled" if should_stop() else outcome["status"]
        emit_execution_event(callback, {**identity, "event": "end", "status": status,
                         "duration_ms": max(0, int((time.perf_counter() - started) * 1000))})
