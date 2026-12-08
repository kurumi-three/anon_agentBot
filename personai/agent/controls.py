"""Durable single-assistant Inbox, consumed only on the runtime worker."""
from __future__ import annotations

import threading
from typing import Any


class RuntimeControls:
    def __init__(self, store: Any, session_id: str, turn_id: str,
                 stop: threading.Event) -> None:
        self._store = store
        self._session_id = session_id
        self._turn_id = turn_id
        self._stop = stop
        self._condition = threading.Condition(threading.RLock())
        self._paused = False
        self._resumed_from_pause = False
        self._closed = False

    def submit(self, command: dict) -> dict:
        with self._condition:
            if self._closed or self._stop.is_set():
                return {"ok": False, "reason": "session_not_active"}
            kind = command.get("command_type")
            if kind == "steer":
                self._condition.notify_all()
                return {"ok": True}
            if kind not in {"append_instruction", "pause", "resume"}:
                return {"ok": False, "reason": "unsupported_command"}
            current = self._store.get_session_command(command["id"])
            if current and current.get("status") == "pending" and kind == "pause":
                self._store.set_session_status(self._session_id, "pausing")
            self._condition.notify_all()
            return {"ok": True}

    def checkpoint(self, *, finish: bool = False,
                   apply_instructions: bool = True,
                   wait_for_resume: bool = True) -> list[dict]:
        """Wait while paused; acknowledge input only when handed to model context.

        Delivery semantics (aligned with DeepSeek Harness Queue vs Steer):
        - ``delivery == 'steer'`` is consumed at the next mid-turn checkpoint
          (between tool rounds) as well as end-of-turn.
        - ``delivery == 'queue'`` stays pending in the queue dock during active
          tool rounds so the user can inspect, edit, remove, or promote it to
          steer; it is consumed once the current turn finishes (``finish=True``)
          or right after resuming from pause.
        """
        with self._condition:
            while not self._closed and not self._stop.is_set():
                commands = self._store.list_session_commands(
                    self._session_id, status="pending", limit=500,
                )
                for command in commands:
                    kind = command["command_type"]
                    if kind not in {"pause", "resume"}:
                        continue
                    was_paused = self._paused
                    self._paused = kind == "pause"
                    if was_paused and not self._paused:
                        self._resumed_from_pause = True
                    status = "paused" if self._paused else "running"
                    self._store.set_session_status(self._session_id, status)
                    self._store.update_session_command(
                        command["id"], status="completed",
                        result={"status": status, "turnId": self._turn_id},
                    )
                if self._paused:
                    if not wait_for_resume:
                        return []
                    # Releases the lock; no busy polling or GUI-thread waiting.
                    self._condition.wait()
                    continue
                incoming = []
                if apply_instructions:
                    allow_queued = finish or self._resumed_from_pause
                    for command in commands:
                        if command["command_type"] != "append_instruction":
                            continue
                        delivery = str(command.get("delivery") or "queue").strip().lower()
                        if not allow_queued and delivery != "steer":
                            continue
                        content = str(command.get("content") or "")
                        message = self._store.append_message(
                            self._session_id, role="user", kind="instruction",
                            content=content, turn_id=self._turn_id,
                            **({"attachments": command["attachments"]} if command.get("attachments") else {}),
                        )
                        if message is None:
                            raise RuntimeError("Unable to persist task instruction")
                        incoming.append({"role": "user", "content": content,
                            **({"_attachments": command["attachments"]} if command.get("attachments") else {})})
                        self._store.update_session_command(
                            command["id"], status="completed",
                            result={"messageId": message["id"], "turnId": self._turn_id,
                                    "appliedTo": "model_context", "delivery": delivery},
                        )
                    self._resumed_from_pause = False
                if finish and not incoming:
                    self._closed = True
                return incoming
            return []

    def close(self, status: str = "cancelled") -> bool:
        """Return whether a control or instruction was still waiting at shutdown."""
        had_pending = False
        with self._condition:
            self._closed = True
            self._condition.notify_all()
            # Commands created concurrently but not dispatched will be rejected
            # by submit(). Never label unconsumed input as applied.
            while True:
                commands = self._store.list_session_commands(
                    self._session_id, statuses=("pending", "processing"), limit=500,
                )
                if not commands:
                    return had_pending
                had_pending = True
                for command in commands:
                    self._store.update_session_command(
                        command["id"],
                        status="cancelled" if status == "cancelled" else "failed",
                        error="runtime_" + status,
                    )
