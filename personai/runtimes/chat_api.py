"""One-turn OpenAI-compatible chat completion runtime (optional tool loop)."""
from __future__ import annotations

import threading
import uuid
from typing import Any, Callable, Optional

from ..agent_runtime import (
    RuntimeBusyError,
    RuntimeEvents,
    RuntimeHandle,
    RuntimeRequest,
)
from ..provider_client import (
    complete_chat_result,
    resolve_model_config,
    resolve_model_config_by_id,
    stream_chat,
)


def _safe_emit(callback: Optional[Callable[..., Any]], *args: Any) -> None:
    if not callable(callback):
        return
    try:
        callback(*args)
    except Exception:
        # UI/network callbacks are observers and must not break provider work.
        return


class ChatApiRuntimeHandle:
    """Cancelable background execution for a single durable Agent turn."""

    def __init__(
        self,
        request: RuntimeRequest,
        events: RuntimeEvents,
        *,
        stream_fn: Callable[..., str],
        resolve_by_id: Callable[[Optional[str]], Any],
        resolve_default: Callable[[str], Any],
        complete_fn: Optional[Callable[..., Any]] = None,
        tools_enabled: Optional[bool] = None,
    ) -> None:
        self.request = request
        self.events = events
        self.provider_session_id = (
            str(request.provider_session_id or "").strip()
            or f"chat-api-session-{uuid.uuid4().hex}"
        )
        self._stream_fn = stream_fn
        self._resolve_by_id = resolve_by_id
        self._resolve_default = resolve_default
        self._complete_fn = complete_fn or complete_chat_result
        self._tools_enabled_override = tools_enabled
        self._messages = list(request.messages)
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._interaction_condition = threading.Condition(threading.RLock())
        self._pending_interactions: dict[str, Optional[dict[str, str]]] = {}
        self._thread: Optional[threading.Thread] = None
        self._started = False
        self._controls = None

    def bind_session_controls(self, store: Any) -> None:
        from ..runtime_controls import RuntimeControls

        self._controls = RuntimeControls(
            store, self.request.session_id, self.request.turn_id, self._stop,
        )

    def control(self, command: dict) -> dict:
        if self._controls is None:
            return {"ok": False, "reason": "controller_unavailable"}
        return self._controls.submit(command)

    def _checkpoint(self, *, finish: bool = False) -> list[dict]:
        return self._controls.checkpoint(finish=finish) if self._controls else []

    def start(self) -> None:
        with self._lock:
            if self._started:
                raise RuntimeError("runtime handle already started")
            self._started = True
            self._thread = threading.Thread(
                target=self._run,
                name=f"chat-api-{self.request.turn_id}",
                daemon=True,
            )
            thread = self._thread
        thread.start()

    def cancel(self) -> None:
        self._stop.set()
        try:
            if self._controls:
                self._controls.close("cancelled")
        finally:
            with self._interaction_condition:
                self._interaction_condition.notify_all()

    def respond_interaction(
        self,
        interaction_id: str,
        decision: str,
        content: str = "",
    ) -> dict[str, Any]:
        normalized_id = str(interaction_id or "").strip()
        normalized_decision = str(decision or "").strip().lower()
        if normalized_decision not in {"approve", "reject", "revise"}:
            return {"ok": False, "reason": "invalid_decision"}
        with self._interaction_condition:
            if normalized_id not in self._pending_interactions:
                return {"ok": False, "reason": "interaction_not_found"}
            if self._pending_interactions[normalized_id] is not None:
                return {"ok": False, "reason": "interaction_stale"}
            self._pending_interactions[normalized_id] = {
                "decision": normalized_decision,
                "content": str(content or "").strip(),
            }
            self._interaction_condition.notify_all()
        return {"ok": True, "reason": "accepted"}

    def is_alive(self) -> bool:
        with self._lock:
            thread = self._thread
        return bool(thread and thread.is_alive())

    def wait(self, timeout: Optional[float] = None) -> bool:
        with self._lock:
            thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def _config(self) -> Any:
        provider_id = str(self.request.target.get("providerId") or "").strip()
        if provider_id:
            config = self._resolve_by_id(provider_id)
            if config is None:
                raise RuntimeError(
                    f"provider configuration unavailable: {provider_id}"
                )
            return config
        return self._resolve_default(self.request.mode)

    def _use_tools(self) -> bool:
        if self._tools_enabled_override is not None:
            return bool(self._tools_enabled_override)
        try:
            from ..tools.policy import is_tools_enabled_for_target, load_tools_config

            return is_tools_enabled_for_target(self.request.target, load_tools_config())
        except Exception:
            return False

    def _run(self) -> None:
        _safe_emit(self.events.on_started)
        if self._stop.is_set():
            _safe_emit(self.events.on_finished, "cancelled")
            return

        def on_delta(text: str) -> None:
            if not self._stop.is_set():
                _safe_emit(self.events.on_delta, text)

        try:
            config = self._config()
            if self.request.target.get("assistantId") == "pet":
                from ..assistant_identity import build_task_prompt

                # Refresh identity and relevant memory on the worker thread.
                # Legacy sessions keep their original worker prompts.
                user_message = next((str(m.get("content") or "") for m in
                                     reversed(self._messages) if m.get("role") == "user"), "")
                self._messages = [
                    {"role": "system", "content": build_task_prompt(user_message)},
                    *(m for m in self._messages if m.get("role") != "system"),
                ]
            from ..task_contract import contract_prompt
            contract_text = contract_prompt(self.request.task_contract)
            from ..task_planning import plan_prompt
            approved_text = plan_prompt(self.request.approved_plan)
            if approved_text:
                contract_text += '\n\n' + approved_text
            if contract_text:
                # Re-inject the immutable requirements on every resumed/follow-up turn.
                if self._messages and self._messages[0].get("role") == "system":
                    self._messages[0] = {**self._messages[0], "content":
                        str(self._messages[0].get("content") or "") + "\n\n" + contract_text}
                else:
                    self._messages.insert(0, {"role": "system", "content": contract_text})
            use_tools = self._use_tools()
            while not self._stop.is_set():
                self._messages.extend(self._checkpoint())
                if self._stop.is_set():
                    break
                if use_tools:
                    full = self._run_with_tools(config, on_delta)
                else:
                    full = self._stream_fn(
                        self._messages,
                        mode=self.request.mode,
                        config=config,
                        on_delta=on_delta,
                        should_stop=self._stop.is_set,
                        max_tokens=self.request.max_tokens,
                        timeout=self.request.timeout,
                    )
                # A requirement received during the final response needs another
                # model call. Keep context, but publish only the final deliverable.
                incoming = self._checkpoint(finish=True)
                if not incoming or self._stop.is_set():
                    break
                if full:
                    self._messages.append({"role": "assistant", "content": full})
                self._messages.extend(incoming)
                _safe_emit(self.events.on_interaction, {"type": "response_reset"})
            if self._stop.is_set():
                _safe_emit(self.events.on_finished, "cancelled")
                return
            if not isinstance(full, str) or not full:
                raise RuntimeError("provider returned an empty assistant message")
            _safe_emit(self.events.on_message, full)
        except Exception as exc:  # noqa: BLE001
            if self._controls:
                try:
                    self._controls.close("cancelled" if self._stop.is_set() else "failed")
                except Exception as cleanup_error:  # Still settle the runtime on storage failure.
                    exc = RuntimeError(f"{exc}; control cleanup failed: {cleanup_error}")
            if self._stop.is_set():
                _safe_emit(self.events.on_finished, "cancelled")
                return
            _safe_emit(self.events.on_error, str(exc))
            _safe_emit(self.events.on_finished, "failed")
            return
        _safe_emit(self.events.on_finished, "completed")

    def _run_with_tools(self, config: Any, on_delta: Callable[[str], None]) -> str:
        from ..tools.loop import run_tool_loop_with_fallback, without_tool_loop_prompts
        from ..tools.policy import load_tools_config
        from ..tools.registry import get_default_registry
        from .. import triage

        tools_cfg = load_tools_config()
        registry = get_default_registry()

        # 消息分诊:用本地小模型判断这句话要不要联网/看屏幕/翻工作区,
        # 按结果收窄工具表、加提示。决策层关闭/不可用/出错都返回 None,
        # 此时 narrowed = registry 原样走、hint_text 空串,行为与现在完全一致。
        triage_result: triage.Triage | None = None
        last_user = ""
        for m in reversed(self._messages):
            if m.get("role") == "user":
                content = m.get("content")
                if isinstance(content, str):
                    last_user = content
                    break
        if last_user:
            triage_result = triage.triage_message(
                last_user,
                history=self._messages,
                window_title=triage.current_window_title(),
            )
        narrowed = triage.narrow_registry(registry, triage_result)
        hint_text = triage_result.hint_text() if triage_result else ""

        def complete_fn(messages, **kwargs):
            self._messages = without_tool_loop_prompts(messages, narrowed)
            # Strip loop-only keys that provider may not understand if mis-forwarded
            tools = kwargs.pop("tools", None)
            tool_choice = kwargs.pop("tool_choice", None)
            # 工具那一跳单独放宽超时:推理模型要先想清楚该不该调工具再回,
            # 沿用请求超时会把它掐断,退化成无工具请求后模型就编造工具调用
            timeout = self.request.timeout
            if tools:
                timeout = max(float(timeout or 0), tools_cfg.tool_timeout_seconds)
            return self._complete_fn(
                messages,
                mode=self.request.mode,
                config=config,
                max_tokens=self.request.max_tokens,
                timeout=timeout,
                should_stop=self._stop.is_set,
                tools=tools,
                tool_choice=tool_choice,
            )

        def stream_fn(messages, **kwargs):
            self._messages = without_tool_loop_prompts(messages, narrowed)
            return self._stream_fn(
                messages,
                mode=self.request.mode,
                config=config,
                on_delta=kwargs.get("on_delta"),
                should_stop=kwargs.get("should_stop") or self._stop.is_set,
                max_tokens=self.request.max_tokens,
                timeout=self.request.timeout,
            )

        def on_tool_event(event: dict) -> None:
            _safe_emit(self.events.on_interaction, event)

        def on_tool_evidence(event: dict) -> None:
            if self.events.on_tool_evidence:
                from ..tool_evidence import sanitize_event
                # Active provider credentials are redacted even inside an
                # otherwise unlabelled result, before persistence or events.
                safe = sanitize_event(event, secrets=(str(getattr(config, "api_key", "") or ""),))
                self.events.on_tool_evidence(safe)

        def request_approval(interaction: dict[str, Any]) -> dict[str, Any]:
            interaction_id = str(interaction.get("interactionId") or "").strip()
            if not interaction_id:
                return {"decision": "reject", "content": "missing interaction id"}
            with self._interaction_condition:
                self._pending_interactions[interaction_id] = None
            _safe_emit(self.events.on_interaction, interaction)
            while not self._stop.is_set():
                # Pause is also safe while waiting for permission. Input remains
                # queued until the tool-loop checkpoint can revise the plan.
                if self._controls:
                    self._controls.checkpoint(apply_instructions=False)
                with self._interaction_condition:
                    if self._pending_interactions.get(interaction_id) is not None:
                        break
                    self._interaction_condition.wait(0.25)
            with self._interaction_condition:
                response = self._pending_interactions.pop(interaction_id, None)
            if self._stop.is_set():
                return {"decision": "cancel", "content": "runtime cancelled"}
            if not isinstance(response, dict):
                return {"decision": "reject", "content": "response unavailable"}
            return response

        # 分诊提示注入在工具轮开始前的最后一刻:只影响本轮,不污染历史
        work_messages = list(self._messages)
        if hint_text and work_messages and work_messages[0].get("role") == "system":
            work_messages[0] = {
                **work_messages[0],
                "content": str(work_messages[0].get("content") or "") + "\n\n" + hint_text,
            }

        return run_tool_loop_with_fallback(
            work_messages,
            registry=narrowed,
            complete_fn=complete_fn,
            stream_fn=stream_fn,
            plain_stream=lambda msgs: stream_fn(msgs, on_delta=lambda _text: None),
            max_rounds=tools_cfg.max_rounds,
            on_delta=on_delta,
            on_tool_event=on_tool_event,
            on_tool_evidence=on_tool_evidence,
            request_approval=request_approval,
            should_stop=self._stop.is_set,
            on_checkpoint=self._checkpoint if self._controls else None,
            log_tag="chat_api",
        )


class ChatApiRuntimeAdapter:
    """Adapter around provider_client.stream_chat() with optional tool loop.

    Handles are returned unstarted. AgentHost first installs the generation
    binding, then calls start(), so even a very fast provider cannot race ahead
    of durable turn ownership.
    """

    runtime_kind = "chat_api"

    def __init__(
        self,
        *,
        stream_fn: Callable[..., str] = stream_chat,
        resolve_by_id: Callable[[Optional[str]], Any] = resolve_model_config_by_id,
        resolve_default: Callable[[str], Any] = resolve_model_config,
        complete_fn: Optional[Callable[..., Any]] = None,
        tools_enabled: Optional[bool] = None,
    ) -> None:
        self._stream_fn = stream_fn
        self._resolve_by_id = resolve_by_id
        self._resolve_default = resolve_default
        self._complete_fn = complete_fn
        self._tools_enabled = tools_enabled

    def _handle(
        self,
        request: RuntimeRequest,
        events: RuntimeEvents,
    ) -> ChatApiRuntimeHandle:
        return ChatApiRuntimeHandle(
            request,
            events,
            stream_fn=self._stream_fn,
            resolve_by_id=self._resolve_by_id,
            resolve_default=self._resolve_default,
            complete_fn=self._complete_fn,
            tools_enabled=self._tools_enabled,
        )

    def create(
        self,
        request: RuntimeRequest,
        events: RuntimeEvents,
    ) -> ChatApiRuntimeHandle:
        return self._handle(request, events)

    def resume(
        self,
        request: RuntimeRequest,
        events: RuntimeEvents,
    ) -> ChatApiRuntimeHandle:
        return self._handle(request, events)

    def send_input(
        self,
        previous: Optional[RuntimeHandle],
        request: RuntimeRequest,
        events: RuntimeEvents,
    ) -> ChatApiRuntimeHandle:
        if previous is not None and previous.is_alive():
            raise RuntimeBusyError("chat_api runtime already has an active turn")
        return self._handle(request, events)

    def cancel(self, handle: RuntimeHandle) -> None:
        handle.cancel()
