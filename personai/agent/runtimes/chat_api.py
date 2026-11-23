"""One-turn OpenAI-compatible chat completion runtime (optional tool loop)."""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Optional

from personai.agent.runtime import (
    QUESTION_ANSWER_MAX_LENGTH,
    RuntimeBusyError,
    RuntimeEvents,
    RuntimeHandle,
    RuntimeLaunchError,
    RuntimeRequest,
    interaction_reply_error,
)
from personai.common.log import get_logger
from personai.providers.model_config import resolve_model_config, resolve_model_config_by_id
from personai.tools.hooks import BeforeToolCallHooks

_log = get_logger(__name__)
QUESTION_TIMEOUT_SECONDS = 300


@dataclass
class _PendingInteraction:
    kind: str
    deadline: float | None
    scoped_approval: bool = False
    response: dict[str, str] | None = None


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
        stream_result_fn: Optional[Callable[..., Any]] = None,
        tools_enabled: Optional[bool] = None,
        tool_hooks: BeforeToolCallHooks | None = None,
        vision_resolver: Optional[Callable[[], Any]] = None,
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
        self._complete_fn = complete_fn
        self._stream_result_fn = stream_result_fn
        self._tool_hooks = tool_hooks
        self._tools_enabled_override = tools_enabled
        self._vision_resolver = vision_resolver
        self._messages = list(request.messages)
        self._shortened_tool_outputs: dict[str, str] = {}
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._interaction_condition = threading.Condition(threading.RLock())
        self._pending_interactions: dict[str, _PendingInteraction] = {}
        self._thread: Optional[threading.Thread] = None
        self._started = False
        self._controls = None
        self._vision_resolved = False
        self._vision_config: Any = None
        self._image_route = "none"
        # Decision 0018: providers this turn may try, in order, and whether one
        # has answered. Once one has, the rest of the turn stays with it.
        self._candidates: list[Any] = []
        self._turn_config: Any = None
        self._committed = False
        self._output_started = False

    # ------------------------------------------------------- image projection

    def _vision_config_for_turn(self) -> Any:
        """Resolve the image-capable provider once per turn.

        The main chat model is usually text-only; sending ``image_url`` parts to
        it fails with a 400. Resolving once per turn keeps the tool loop on a
        single model instead of flipping mid-loop.
        """
        if not self._vision_resolved:
            self._vision_resolved = True
            try:
                from personai.providers.model_config import resolve_vision_model_config

                resolver = self._vision_resolver or resolve_vision_model_config
                self._vision_config = resolver()
            except Exception as exc:  # noqa: BLE001
                _log.warning(f"解析视觉模型失败，本轮按纯文本处理: {exc}")
                self._vision_config = None
        return self._vision_config

    @staticmethod
    def _turn_attachments(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Attachments carried by this turn's user input.

        Not simply the newest ``role == 'user'`` message: the host appends
        synthetic user-role context (the file-permission snapshot) after the real
        prompt, so that heuristic would always see an attachment-free message.
        Everything after the last assistant reply is this turn's input.
        """
        last_reply = -1
        for index, message in enumerate(messages):
            if str(message.get("role") or "") == "assistant":
                last_reply = index
        for message in reversed(messages[last_reply + 1:]):
            if str(message.get("role") or "") == "user" and message.get("_attachments"):
                return list(message.get("_attachments") or [])
        return []

    @staticmethod
    def _as_ref(raw: Any):
        from personai.attachments.store import AttachmentRef

        if isinstance(raw, AttachmentRef):
            return raw
        if isinstance(raw, dict) and raw.get("attachmentId"):
            return AttachmentRef.from_json(raw)
        return None

    def _materialize(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Turn stored references into content parts for an image-capable route."""
        from personai.attachments.store import image_part

        projected: list[dict[str, Any]] = []
        for message in messages:
            raw_refs = message.get("_attachments") or []
            if not raw_refs:
                projected.append(message)
                continue
            parts: list[dict[str, Any]] = []
            text = str(message.get("content") or "")
            if text:
                parts.append({"type": "text", "text": text})
            for raw in raw_refs:
                ref = self._as_ref(raw)
                if ref is None:
                    continue
                try:
                    parts.append(image_part(ref))
                except Exception as exc:  # noqa: BLE001
                    _log.warning(f"图片 {ref.attachment_id} 读取失败，本轮跳过: {exc}")
            if not parts:
                projected.append({**{k: v for k, v in message.items() if k != "_attachments"}})
                continue
            projected.append({**{k: v for k, v in message.items() if k != "_attachments"},
                              "content": parts})
        return projected

    def _offload(self, messages: list[dict[str, Any]], *, reason: str) -> list[dict[str, Any]]:
        """Replace image bytes with text on a route that cannot see them.

        A text-only model must never receive image parts (400), but it still has
        to know the image existed, so the placeholder names the file and says
        why the content is unavailable.
        """
        from personai.attachments.store import offload_placeholder

        projected: list[dict[str, Any]] = []
        for message in messages:
            raw_refs = message.get("_attachments") or []
            if not raw_refs:
                projected.append(message)
                continue
            notes = []
            for raw in raw_refs:
                ref = self._as_ref(raw)
                if ref is None:
                    continue
                notes.append(offload_placeholder(ref, reason=reason))
            text = str(message.get("content") or "")
            if notes:
                text = (text + "\n\n" if text else "") + "\n".join(notes)
            projected.append({**{k: v for k, v in message.items() if k != "_attachments"},
                              "content": text})
        return projected

    _VISION_CLAUSE = (
        "当前对话上下文包含用户附带的图片，你能看到图片内容。"
        "不要说「没有图像识别工具」「无法查看图片」或要求用户重新描述图片；"
        "直接根据图片内容回答，需要更多细节时再问具体问题。"
    )

    @staticmethod
    def _with_system_note(messages: list[dict[str, Any]], note: str) -> list[dict[str, Any]]:
        """Append one capability statement to the system message."""
        if not note:
            return messages
        shaped = [dict(message) for message in messages]
        for message in shaped:
            if message.get("role") == "system":
                base = str(message.get("content") or "").strip()
                message["content"] = f"{base}\n\n{note}".strip() if base else note
                return shaped
        return [{"role": "system", "content": note}, *shaped]

    def _project(self, messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], Any, Any]:
        """Decide this call's route and shape the messages for it.

        A main model explicitly declared image-capable keeps its images and
        handles the turn itself. Text-only main models use the vision fallback
        for new images, and text placeholders for historical images.
        """
        self._image_route = "text"
        # 整个上下文都没有附件时直接原样返回，既不查历史也不碰视觉配置。
        if not any(message.get("_attachments") for message in messages):
            base_config = self._config()
            return messages, base_config, base_config
        base_config = self._config()
        if getattr(base_config, "supports_images", False) is True:
            self._image_route = "main-vision"
            # Includes historical images, so follow-up questions and tool results
            # remain on the main model with access to the same picture.
            return self._with_system_note(self._materialize(messages), self._VISION_CLAUSE), base_config, base_config
        if not self._turn_attachments(messages):
            return self._offload(messages, reason="history"), base_config, base_config
        vision = self._vision_config_for_turn()
        if vision is None:
            # Degrade loudly instead of letting the model invent a reason.
            self._image_route = "unconfigured"
            _log.warning("本轮带图片，但没有配置视觉模型；已降级为纯文本")
            return self._offload(messages, reason="no_vision_model"), base_config, base_config
        self._image_route = "vision"
        return self._with_system_note(self._materialize(messages), self._VISION_CLAUSE), vision, base_config

    def bind_session_controls(self, store: Any) -> None:
        from personai.agent.controls import RuntimeControls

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
        answer = str(content or "").strip()
        with self._interaction_condition:
            pending = self._pending_interactions.get(normalized_id)
            if pending is None:
                return {"ok": False, "reason": "interaction_not_found"}
            if (pending.response is not None or self._stop.is_set()
                    or pending.deadline is not None and time.monotonic() >= pending.deadline):
                return {"ok": False, "reason": "interaction_stale"}
            error = interaction_reply_error(pending.kind, normalized_decision, answer,
                                            scoped_approval=pending.scoped_approval)
            if error:
                return {"ok": False, "reason": error}
            pending.response = {
                "decision": normalized_decision,
                "content": answer,
            }
            self._interaction_condition.notify_all()
        return {"ok": True, "reason": "accepted"}

    def _wait_for_interaction(self, interaction: dict[str, Any], *, deadline: float | None = None) -> dict[str, str]:
        interaction_id = str(interaction.get("interactionId") or "").strip()
        if not interaction_id:
            return {"decision": "reject", "content": "missing interaction id"}
        with self._interaction_condition:
            if self._stop.is_set():
                return {"decision": "cancel", "content": "runtime cancelled"}
            pending = _PendingInteraction(str(interaction.get("type") or "confirmation"), deadline,
                                          scoped_approval=bool(interaction.get("approvalScope")))
            self._pending_interactions[interaction_id] = pending
        try:
            _safe_emit(self.events.on_interaction, interaction)
            while not self._stop.is_set():
                if self._controls:
                    # A question can settle while paused. The next work checkpoint
                    # still waits for the user to resume before model or tool work.
                    self._controls.checkpoint(apply_instructions=False, wait_for_resume=pending.kind != "question")
                with self._interaction_condition:
                    if self._stop.is_set():
                        break
                    if pending.response is not None:
                        return pending.response
                    remaining = None if deadline is None else deadline - time.monotonic()
                    if remaining is not None and remaining <= 0:
                        return {"decision": "timeout", "content": ""}
                    self._interaction_condition.wait(0.25 if remaining is None else min(0.25, remaining))
            return {"decision": "cancel", "content": "runtime cancelled"}
        finally:
            with self._interaction_condition:
                self._pending_interactions.pop(interaction_id, None)

    def _ask_user(self, question: str) -> str | None:
        from personai.tools.ask_user import QuestionTimedOut

        interaction = {
            "type": "question", "status": "waiting", "interactionId": f"question-{uuid.uuid4().hex}",
            "title": "桌宠有个问题", "message": question, "maxLength": QUESTION_ANSWER_MAX_LENGTH,
        }
        settled = {**interaction, "status": "cancelled"}
        try:
            response = self._wait_for_interaction(interaction, deadline=time.monotonic() + QUESTION_TIMEOUT_SECONDS)
            if self._stop.is_set():
                return None
            if response["decision"] == "timeout":
                settled["status"] = "timed_out"
                raise QuestionTimedOut("question_timeout: 等待回答超时，本轮已停止。你可以在原对话补充要求后继续。")
            if response["decision"] == "answer":
                settled.update(status="answered", answer=response["content"])
                return response["content"]
            return None
        finally:
            _safe_emit(self.events.on_interaction, settled)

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
        if self._turn_config is not None:
            return self._turn_config
        target = getattr(self.request, "target", None) or {}
        provider_id = str(target.get("providerId") or "").strip()
        if provider_id:
            config = self._resolve_by_id(provider_id)
            if config is None:
                raise RuntimeError(
                    f"provider configuration unavailable: {provider_id}"
                )
            # A helper bound to a model keeps it; no fallback (decision 0018).
            self._candidates = [config]
        else:
            from personai.providers import fallback
            self._candidates = fallback.candidates(
                self._resolve_default(self.request.mode), resolve_by_id=self._resolve_by_id)
        self._turn_config = self._candidates[0]
        return self._turn_config

    def _routed(self, messages: list[dict[str, Any]],
                request: Callable[[list[dict[str, Any]], Any], Any], *, tool_schemas=None) -> Any:
        """Shape the messages for this call and send them with request().

        While the turn has shown no output and run no tool, a failure that is
        the provider's moves the call to the next fallback provider. The first
        answer from the turn's model fixes it for the rest of the turn. A call
        routed to the vision model is never moved and fixes nothing
        (decision 0018).
        """
        from personai.providers import fallback

        self._config()
        earlier: list[str] = []
        while True:
            projected, call_config, base = self._project(messages)
            if self.request.tool_output_budget:
                from personai.agent.tool_context_budget import fit
                projected = fit(projected, tool_schemas, call_config, self.request.max_tokens,
                                self.request.session_id, self._shortened_tool_outputs)
            on_turn_model = call_config is base
            index = next((i for i, c in enumerate(self._candidates) if c is base), 0)
            if not earlier and self.events.on_step_start and not self._stop.is_set():
                self.events.on_step_start()
            try:
                result = request(projected, call_config)
            except Exception as exc:
                verdict = (fallback.classify(exc) if on_turn_model and len(self._candidates) > 1
                           else None)
                if verdict is not None and verdict.switch:
                    # Even when the turn cannot move any more, the next turn
                    # starts with a provider that is not resting.
                    fallback.rests().rest(str(getattr(base, "provider_id", "") or ""),
                                          verdict.rest_seconds, verdict.category)
                movable = (verdict is not None and verdict.switch and not self._committed
                           and not self._output_started and not self._stop.is_set()
                           and index + 1 < len(self._candidates))
                current = f"{fallback.label(base)}：{exc}"
                if not movable:
                    if earlier:
                        _note_attempts(exc, earlier + [current])
                    raise
                earlier.append(current)
                _log.warning("模型 %s 不可用（%s），换下一个备用模型", fallback.label(base), verdict.category)
                self._turn_config = self._candidates[index + 1]
                continue
            # Any answer, the vision model's too, may lead to tool calls, so
            # nothing after it moves to another provider.
            self._committed = True
            if on_turn_model and index:
                _safe_emit(self.events.on_interaction, {
                    "type": "model_fallback",
                    "from": fallback.label(self._candidates[0]),
                    "to": fallback.label(base),
                    "providerId": str(getattr(base, "provider_id", "") or ""),
                    "skipped": index,
                })
            return result

    def _assemble(self):
        """This turn's assembly from the channel's assembler (agent/turn_assembly)."""
        from personai.agent.turn_assembly import AssemblyInput, assemble
        from personai.tools.policy import load_tools_config
        from personai.tools.registry import get_default_registry

        return assemble(AssemblyInput(
            conversation=dict(self.request.conversation or {}),
            target=getattr(self.request, "target", None),
            approval_available=bool(self.request.approval_available),
            tools_enabled=self._tools_enabled_override,
            load_registry=get_default_registry,
            load_tools_config=load_tools_config,
            session_id=str(self.request.session_id or ""),
        ))

    def _run(self) -> None:
        from personai.agent.context_service import turn_runtime_context

        # 工作线程是新线程、contextvar 为空；整轮（含工具环里的每一跳）都记到这个来源
        with turn_runtime_context(self.request, should_stop=self._stop.is_set):
            self._run_turn()

    def _run_turn(self) -> None:
        _safe_emit(self.events.on_started)
        if self._stop.is_set():
            _safe_emit(self.events.on_finished, "cancelled")
            return

        def on_delta(text: str) -> None:
            if not self._stop.is_set():
                if text:
                    # Output the user has seen: no fallback after this (0018).
                    self._output_started = True
                _safe_emit(self.events.on_delta, text)

        try:
            config = self._config()
            if self.request.context_compaction:
                from personai.agent.compaction import prepare_desktop_context
                prepared = prepare_desktop_context(self.request, self._messages, config=config,
                                                   complete=self._complete_fn, stopped=self._stop.is_set)
            else:
                prepared = self.request.prepare_context(self._messages, config=config, should_stop=self._stop.is_set)
            self._messages = prepared.messages
            assembly = self._assemble()
            use_tools = assembly.use_tools
            checked = assembly.preflight(self._messages, self._stop.is_set)
            self._messages = checked.messages
            if checked.disable_tools:
                use_tools = False
                _log.info("本轮不带工具：%s", checked.reason)
            while not self._stop.is_set():
                self._messages.extend(self._checkpoint())
                if self._stop.is_set():
                    break
                if use_tools:
                    full = self._run_with_tools(config, on_delta, assembly)
                else:
                    full = self._routed(self._messages, lambda projected, call_config: self._stream_fn(
                        projected,
                        mode=self.request.mode,
                        config=call_config,
                        on_delta=on_delta,
                        should_stop=self._stop.is_set,
                        max_tokens=self.request.max_tokens,
                        timeout=self.request.timeout,
                    ))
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
            from personai.tools.ask_user import QuestionTimedOut
            from personai.tools.loop import ToolBudgetReached
            interrupted = isinstance(exc, (ToolBudgetReached, QuestionTimedOut))
            if self._controls:
                try:
                    self._controls.close("cancelled" if self._stop.is_set() else "interrupted" if interrupted else "failed")
                except Exception as cleanup_error:  # Still settle the runtime on storage failure.
                    interrupted = False
                    exc = RuntimeError(f"{exc}; control cleanup failed: {cleanup_error}")
            if self._stop.is_set():
                _safe_emit(self.events.on_finished, "cancelled")
                return
            # 异常消息为空时不能直通：下游 host.on_error 会兜底成 "runtime failed"，
            # UI 再翻译成「Agent 运行环境不可用」，把真实故障类型说错。
            message = str(exc).strip() or f"{type(exc).__name__}(无错误消息)"
            _safe_emit(self.events.on_error, message)
            _safe_emit(self.events.on_finished, "interrupted" if interrupted else "failed")
            return
        _safe_emit(self.events.on_finished, "completed")

    def _run_with_tools(self, config: Any, on_delta: Callable[[str], None], assembly: Any = None) -> str:
        from personai.tools.ask_user import ask_user_spec
        from personai.tools.loop import run_tool_loop_with_fallback, without_tool_loop_prompts
        from personai.tools.policy import load_tools_config
        from personai.security.injection import model_location

        tools_cfg = load_tools_config()
        plan = (assembly or self._assemble()).tool_loop(tools_cfg)
        registry = plan.registry
        if self.request.tool_output_budget:
            from personai.agent import command_output
            if registry.get(command_output.COMMAND) or command_output.available(self.request.session_id):
                registry = registry.copy()
                registry.register(command_output.spec(self.request.session_id), replace=True)
        if (self.request.question_available and plan.approval_available
                and self.events.on_interaction is not None):
            registry = registry.copy()
            registry.register(ask_user_spec(self._ask_user), replace=True)

        def complete_fn(messages, *, tools=None, tool_choice=None, on_delta=None):
            self._messages = without_tool_loop_prompts(messages, registry)
            # 工具那一跳单独放宽超时:推理模型要先想清楚该不该调工具再回,
            # 沿用请求超时会把它掐断,退化成无工具请求后模型就编造工具调用
            timeout = self.request.timeout
            if tools:
                timeout = max(float(timeout or 0), tools_cfg.tool_timeout_seconds)
            request_fn = self._stream_result_fn if on_delta is not None else self._complete_fn
            stream_options = {"on_delta": on_delta} if on_delta is not None else {}
            return self._routed(messages, lambda projected, call_config: request_fn(
                projected,
                mode=self.request.mode,
                config=call_config,
                max_tokens=self.request.max_tokens,
                timeout=timeout,
                should_stop=self._stop.is_set,
                tools=tools,
                tool_choice=tool_choice,
                **stream_options,
            ), tool_schemas=tools)

        def stream_fn(messages, **kwargs):
            self._messages = without_tool_loop_prompts(messages, registry)
            return self._routed(messages, lambda projected, call_config: self._stream_fn(
                projected,
                mode=self.request.mode,
                config=call_config,
                on_delta=kwargs.get("on_delta"),
                should_stop=kwargs.get("should_stop") or self._stop.is_set,
                max_tokens=self.request.max_tokens,
                timeout=self.request.timeout,
            ))

        def on_tool_event(event: dict) -> None:
            _safe_emit(self.events.on_interaction, event)

        def on_tool_evidence(event: dict) -> str | None:
            if not self.events.on_tool_evidence:
                return None
            from personai.agent.tool_evidence import sanitize_event
            # Include fallback providers (0018) and the vision route, if resolved.
            candidates = self._candidates or [config]
            secrets = tuple(str(getattr(item, "api_key", "") or "") for item in (*candidates, self._vision_config))
            safe = sanitize_event(event, secrets=secrets)
            if self.request.tool_output_budget:
                from personai.agent.command_output import retained_output
                if output := retained_output(event, secrets=secrets):
                    safe["_commandOutput"] = output
            return self.events.on_tool_evidence(safe)

        def request_approval(interaction: dict[str, Any]) -> dict[str, Any]:
            if not plan.approval_available:
                return {'decision': 'reject', 'content': '本轮不能展示确认，此操作未执行。'}
            return self._wait_for_interaction(interaction)

        return run_tool_loop_with_fallback(
            list(self._messages),
            registry=registry,
            complete_fn=complete_fn,
            stream_fn=stream_fn,
            plain_stream=lambda msgs: stream_fn(msgs, on_delta=lambda _text: None),
            max_rounds=plan.max_rounds,
            on_delta=on_delta,
            on_tool_event=on_tool_event,
            on_tool_evidence=on_tool_evidence,
            request_approval=request_approval,
            approval_available=plan.approval_available,
            should_stop=self._stop.is_set,
            on_checkpoint=self._checkpoint if self._controls else None,
            log_tag="chat_api",
            pause_on_budget=self.request.pause_on_tool_budget,
            parallel_searches=plan.parallel_searches,
            tool_hooks=self._tool_hooks,
            model_location=self._turn_model_location(config, model_location),
            stream_result_fn=complete_fn if self._stream_result_fn is not None else None,
            on_response_reset=lambda: on_tool_event({"type": "response_reset"}),
        )

    def _turn_model_location(self, config: Any, locate: Callable[[str], str]) -> str:
        """Where this turn's tool output can be sent. A turn with images may route
        tool rounds to the vision model, and a failing provider may hand the
        turn to a fallback one (0018), so every model this turn can use is
        checked: any cloud model makes it cloud, and "local" needs all of them to
        be local; anything else is unknown."""
        configs = list(getattr(self, "_candidates", None) or [config])
        if any(message.get("_attachments") for message in self._messages):
            configs.append(self._vision_config_for_turn())
        places = {locate(str(getattr(item, "base_url", "") or "")) for item in configs if item is not None}
        if "cloud" in places:
            return "cloud"
        if places == {"local"}:
            return "local"
        return "unknown"


def _note_attempts(exc: BaseException, attempts: list[str]) -> None:
    """Name every provider the turn tried, keeping the exception's type: the
    tool loop decides by type whether a failure may get a tool-free reply."""
    try:
        exc.args = ("默认模型和备用模型都没能回答：" + "；".join(attempts),)
    except Exception:  # noqa: BLE001
        pass


def _unassembled(*_args, **_kwargs):
    raise RuntimeLaunchError('chat_api 运行时未装配模型服务')


class ChatApiRuntimeAdapter:
    """Adapter around ModelService.stream_chat() with optional tool loop.

    Handles are returned unstarted. AgentHost first installs the generation
    binding, then calls start(), so even a very fast provider cannot race ahead
    of durable turn ownership.
    """

    runtime_kind = "chat_api"

    def __init__(
        self,
        *,
        models: Optional[Callable[[], Any]] = None,
        stream_fn: Optional[Callable[..., str]] = None,
        resolve_by_id: Callable[[Optional[str]], Any] = resolve_model_config_by_id,
        resolve_default: Callable[[str], Any] = resolve_model_config,
        complete_fn: Optional[Callable[..., Any]] = None,
        tools_enabled: Optional[bool] = None,
        tool_hooks: BeforeToolCallHooks | None = None,
    ) -> None:
        """models returns the current ModelService and is called once per turn,
        so a stopped model plugin refuses the turn instead of serving a stale
        instance. stream_fn/complete_fn override the matching service method.
        """
        self._models = models
        self._stream_fn = stream_fn
        self._resolve_by_id = resolve_by_id
        self._resolve_default = resolve_default
        self._complete_fn = complete_fn
        self._tool_hooks = tool_hooks
        self._tools_enabled = tools_enabled

    def _handle(
        self,
        request: RuntimeRequest,
        events: RuntimeEvents,
    ) -> ChatApiRuntimeHandle:
        stream_fn, complete_fn = self._stream_fn, self._complete_fn
        stream_result_fn = None
        if stream_fn is None or complete_fn is None:
            if self._models is not None:
                # Resolve once per turn: a stopped model plugin refuses here,
                # before the turn starts, as get_model_service() did.
                service = self._models()
                stream_fn = stream_fn or service.stream_chat
                if complete_fn is None:
                    complete_fn = service.complete_chat_result
                    channel = (request.conversation or {}).get("channel")
                    if channel in ("pet", "desktop") and events.on_delta and events.on_interaction:
                        stream_result_fn = getattr(service, "stream_chat_result", None)
            else:
                # Test doubles may supply only the path they exercise; an
                # unassembled path fails loudly if a turn actually reaches it.
                stream_fn = stream_fn or _unassembled
                complete_fn = complete_fn or _unassembled
        return ChatApiRuntimeHandle(
            request,
            events,
            stream_fn=stream_fn,
            resolve_by_id=self._resolve_by_id,
            resolve_default=self._resolve_default,
            complete_fn=complete_fn,
            stream_result_fn=stream_result_fn,
            tools_enabled=self._tools_enabled,
            tool_hooks=self._tool_hooks,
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
