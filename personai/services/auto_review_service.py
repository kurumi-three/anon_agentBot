"""自动验收：委托执行完成后，让一个独立评审节点先审一遍。

事件驱动（agent.session.finished → status=completed 的根会话），模型调用放
后台线程，结论写进和人工验收同一条记录（evaluator_id=auto-reviewer），
用户随时可以改判。开关 app-config `autoReview.enabled`，默认关闭：
自动验收会额外消耗一次模型调用，由用户决定要不要开。

`request_review()` 是模块级入口，桌宠空间的「让桌宠先审一遍」按钮也走它；
同一会话同一产出只会有一次在途评审。
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject

from personai.agent import auto_evaluation as agent_auto_evaluation, sessions as agent_sessions
from personai.common import event_bus
from personai.common.log import get_logger
from . import notification_service

_log = get_logger("services.auto_review")

_lock = threading.Lock()
_in_flight: dict[str, int] = {}
_threads: set[threading.Thread] = set()

_VERDICT_LABELS = {"accepted": "通过", "rejected": "未通过", "blocked": "受阻"}


def _notify_result(session: dict, result: dict) -> None:
    evaluation = result.get("evaluation") or {}
    status = str(evaluation.get("status") or "")
    label = _VERDICT_LABELS.get(status)
    if not label:
        return
    title = f"自动验收：{label}"
    body = str(evaluation.get("summary") or "").strip() or str(session.get("title") or "")
    notification_service.notify(title, body)


def request_review(
    session_id: str,
    *,
    source: str = "manual",
    complete: Optional[Callable[..., str]] = None,
    on_done: Optional[Callable[[dict], None]] = None,
    wait: bool = False,
) -> dict:
    """Start a review in the background; returns immediately with a reason.

    ``wait=True`` runs synchronously (tests and CLI). One in-flight review per
    session output: a second request while the first runs is reported as
    ``review_in_flight``.
    """
    normalized = str(session_id or "").strip()
    session = agent_sessions.get_session(normalized)
    ok, reason = agent_auto_evaluation.reviewable(session)
    if not ok:
        return {"ok": False, "reason": reason, "sessionId": normalized}
    version = int(agent_sessions.message_stats(normalized)["latestVersion"])
    with _lock:
        if _in_flight.get(normalized) == version:
            return {"ok": True, "reason": "review_in_flight", "sessionId": normalized}
        _in_flight[normalized] = version

    def run() -> dict:
        try:
            result = agent_auto_evaluation.review_session(normalized, complete=complete)
        except Exception as exc:  # noqa: BLE001 — 后台线程绝不能抛
            _log.warning("自动验收异常 %s: %s", normalized, exc, exc_info=True)
            result = {"ok": False, "reason": "internal_error", "sessionId": normalized}
        finally:
            with _lock:
                if _in_flight.get(normalized) == version:
                    _in_flight.pop(normalized, None)
        if result.get("ok"):
            _log.info(
                "自动验收完成 %s（%s）：%s", normalized, source,
                str((result.get("evaluation") or {}).get("status") or ""),
            )
            _notify_result(session or {}, result)
        else:
            _log.info("自动验收未记录 %s（%s）：%s", normalized, source, result.get("reason"))
        if on_done is not None:
            try:
                on_done(result)
            except Exception:  # noqa: BLE001
                pass
        return result

    if wait:
        return run()
    thread = threading.Thread(target=run, name=f"auto-review-{normalized[-8:]}", daemon=True)
    with _lock:
        _threads.add(thread)
    thread.start()
    return {"ok": True, "reason": "review_started", "sessionId": normalized}


def in_flight(session_id: str) -> bool:
    with _lock:
        return str(session_id or "").strip() in _in_flight


def reset_for_tests() -> None:
    with _lock:
        _in_flight.clear()
        _threads.clear()


class AutoReviewService(QObject):
    """订阅会话完成事件；开关在每个事件到来时重查，设置页改动即时生效。"""

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._unsubscribe: Optional[Callable[[], None]] = None

    def start(self) -> None:
        cfg = agent_auto_evaluation.auto_review_config()
        _log.info("自动验收服务启动（当前%s）", "开启" if cfg["enabled"] else "关闭")
        self._unsubscribe = event_bus.subscribe(
            self._on_session_finished, event_types={"agent.session.finished"},
        )

    def stop(self) -> None:
        if self._unsubscribe is not None:
            try:
                self._unsubscribe()
            except Exception:  # noqa: BLE001
                pass
            self._unsubscribe = None

    def _on_session_finished(self, event: dict[str, Any]) -> None:
        try:
            payload = event.get("payload") if isinstance(event, dict) else None
            if not isinstance(payload, dict):
                return
            if str(payload.get("status") or "") != "completed":
                return
            if not agent_auto_evaluation.auto_review_config()["enabled"]:
                return
            session_id = str(payload.get("sessionId") or "").strip()
            if not session_id:
                return
            request_review(session_id, source="auto")
        except Exception:  # noqa: BLE001 — 订阅回调绝不能影响执行链路
            _log.warning("自动验收触发异常", exc_info=True)
