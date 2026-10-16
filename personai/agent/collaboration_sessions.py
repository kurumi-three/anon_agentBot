"""Persistent event wrappers for multi-helper collaboration runs (task_execution)."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from personai.agent.host import AgentHost, get_agent_host
from personai.memory import decision_cards
from personai.common.log import get_logger

_log = get_logger("discussion_sessions")


def _callback(events: Any, name: str) -> Optional[Callable[..., None]]:
    callback = getattr(events, name, None)
    return callback if callable(callback) else None


@dataclass
class PersistedDiscussionEvents:
    """Duck-typed DiscussionEvents wrapper backed by SQLite.

    Streaming deltas are deliberately forwarded without persistence. A single
    complete message is stored when the speaker finishes, keeping the session
    log compact and suitable for later paging from a mobile or server client.
    """

    session_id: str
    downstream: Any
    host: AgentHost = field(default_factory=get_agent_host, repr=False)
    # 收敛沉淀用的上下文:话题与参与帮手名(决策卡要写进去)。
    topic: str = ""
    participant_names: list[str] = field(default_factory=list)
    # 会话种类:casual(桌宠自发闲聊)不落决策卡——闲聊不是知识,进知识库是污染
    kind: str = "discussion"
    _active_turns: dict[str, str] = field(default_factory=dict)
    _closed: bool = False
    _lock: threading.RLock = field(default_factory=threading.RLock)

    def _persist(self, operation: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        try:
            return operation(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            # Persistence must not stop an otherwise healthy model run.
            _log.warning(f"Failed to persist agent session: {exc}")
            return None

    def _forward(self, name: str, *args: Any) -> None:
        callback = _callback(self.downstream, name)
        if callback:
            callback(*args)

    def _close(self, status: str) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            active_turns = list(self._active_turns.values())
            self._active_turns.clear()
        turn_status = "failed" if status == "failed" else "cancelled"
        for turn_id in active_turns:
            self._persist(self.host.finish_turn, turn_id, turn_status)
        self._persist(self.host.settle_session, self.session_id, status)

    def on_moderator(self, text: str) -> None:
        self._persist(
            self.host.append_message,
            self.session_id,
            role="moderator",
            kind="moderator",
            content=text,
        )
        self._forward("on_moderator", text)

    def on_speaker_start(self, member_id: str, name: str) -> None:
        turn = self._persist(self.host.start_turn, self.session_id, member_id)
        if turn:
            with self._lock:
                previous = self._active_turns.pop(member_id, None)
                self._active_turns[member_id] = turn["id"]
            if previous:
                self._persist(self.host.finish_turn, previous, "interrupted")
        self._forward("on_speaker_start", member_id, name)

    def on_delta(self, member_id: str, text: str) -> None:
        self._forward("on_delta", member_id, text)

    def active_turn_id(self, member_id: str) -> str:
        """Expose the parent Turn link for child Agent sessions."""
        with self._lock:
            return str(self._active_turns.get(str(member_id or ""), "") or "")

    def on_speaker_done(self, member_id: str, full_text: str) -> None:
        with self._lock:
            turn_id = self._active_turns.pop(member_id, None)
        self._persist(
            self.host.append_message,
            self.session_id,
            role="assistant",
            kind="speaker",
            content=full_text,
            agent_id=member_id,
            turn_id=turn_id,
        )
        if turn_id:
            self._persist(self.host.finish_turn, turn_id, "completed")
        self._forward("on_speaker_done", member_id, full_text)

    def on_summary(self, text: str) -> None:
        self._persist(
            self.host.append_message,
            self.session_id,
            role="moderator",
            kind="summary",
            content=text,
        )
        self._close("completed")
        # 收敛沉淀:落一张决策卡供后续委托检索注入(Assay 式知识闭环)。
        # 与 _persist 同哲学:沉淀失败绝不影响一场健康的收敛。
        # 闲聊(casual)不沉淀——桌宠自发聊天的收尾不是可复用的决策。
        if self.kind != "casual":
            try:
                decision_cards.add_card_from_summary(
                    self.session_id, self.topic, text, self.participant_names
                )
            except Exception as exc:  # noqa: BLE001
                _log.warning(f"决策卡沉淀失败: {exc}")
        self._forward("on_summary", text)

    def on_error(self, text: str) -> None:
        self._persist(
            self.host.append_message,
            self.session_id,
            role="system",
            kind="error",
            content=text,
            status="failed",
        )
        self._close("failed")
        self._forward("on_error", text)

    def on_timing(self, label: str, seconds: float) -> None:
        self._forward("on_timing", label, seconds)

    def on_finished(self) -> None:
        # A normal run closes in on_summary; reaching finished while still open
        # means it was cancelled before a summary could be produced.
        self._close("cancelled")
        self._forward("on_finished")


def create_persisted_events(
    *,
    topic: str,
    participants: list[dict],
    events: Any,
    kind: str,
    workspace_id: str = "",
    harness_spec: Optional[dict] = None,
) -> tuple[Any, str]:
    """Create a persistent session and return an event-compatible wrapper.

    If SQLite is unavailable, the original callbacks are returned so existing
    discussion behavior remains usable.
    """
    try:
        host = get_agent_host()
        session = host.create_session(
            kind=kind,
            title=(topic or "").strip()[:80],
            topic=(topic or "").strip(),
            workspace_id=workspace_id,
            participants=participants,
            **({"harness_spec": harness_spec} if harness_spec is not None else {}),
        )
        session_id = str(session.get("id") or "")
        if not session_id:
            return events, ""
        return (
            PersistedDiscussionEvents(
                session_id,
                events,
                host=host,
                topic=(topic or "").strip(),
                participant_names=[str(p.get("name") or "") for p in participants if p.get("name")],
                kind=str(kind or "discussion"),
            ),
            session_id,
        )
    except Exception as exc:  # noqa: BLE001
        if harness_spec is not None:
            # Harness runs require a durable identity before any model call.
            raise
        _log.warning(f"Failed to create agent session, using transient callbacks: {exc}")
        return events, ""
