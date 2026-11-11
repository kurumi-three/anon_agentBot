"""One-turn OpenAI-compatible chat completion runtime (optional tool loop)."""
from __future__ import annotations

import threading
import uuid
from typing import Any, Callable, Optional

from personai.agent.runtime import (
    RuntimeBusyError,
    RuntimeEvents,
    RuntimeHandle,
    RuntimeLaunchError,
    RuntimeRequest,
)
from personai.common.log import get_logger
from personai.providers.model_config import resolve_model_config, resolve_model_config_by_id

_log = get_logger(__name__)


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
        self._tools_enabled_override = tools_enabled
        self._vision_resolver = vision_resolver
        self._messages = list(request.messages)
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._interaction_condition = threading.Condition(threading.RLock())
        self._pending_interactions: dict[str, Optional[dict[str, str]]] = {}
        self._thread: Optional[threading.Thread] = None
        self._started = False
        self._controls = None
        self._vision_resolved = False
        self._vision_config: Any = None
        self._image_route = "none"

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
        target = getattr(self.request, "target", None) or {}
        provider_id = str(target.get("providerId") or "").strip()
        if provider_id:
            config = self._resolve_by_id(provider_id)
            if config is None:
                raise RuntimeError(
                    f"provider configuration unavailable: {provider_id}"
                )
            return config
        return self._resolve_default(self.request.mode)

    def _is_group(self) -> bool:
        from personai.agent.conversation import is_group_profile

        return is_group_profile(self.request.conversation)

    def _assemble(self):
        """This turn's assembly from the channel's assembler (agent/turn_assembly)."""
        from personai.agent.turn_assembly import AssemblyInput, assemble
        from personai.tools.policy import load_tools_config
        from personai.tools.registry import get_default_registry

        if str((self.request.conversation or {}).get("channel") or "") == "qq":
            # Transitional: QQ policy still lives in this class until it moves to
            # channels/qq_tools.py and registers an assembler (controller split, PR D).
            return self._legacy_qq_assembly()
        return assemble(AssemblyInput(
            conversation=dict(self.request.conversation or {}),
            target=getattr(self.request, "target", None),
            approval_available=bool(self.request.approval_available),
            tools_enabled=self._tools_enabled_override,
            load_registry=get_default_registry,
            load_tools_config=load_tools_config,
        ))

    def _legacy_qq_assembly(self):
        """The QQ decisions this class has always made, as a TurnAssembly."""
        from personai.agent.turn_assembly import PreflightResult, ToolLoopPlan, TurnAssembly
        from personai.tools.registry import get_default_registry

        group = self._is_group()

        def tool_loop(tools_cfg):
            return ToolLoopPlan(
                registry=self._restrict_registry_for_friend(get_default_registry()),
                max_rounds=min(3, tools_cfg.max_rounds) if group else tools_cfg.max_rounds,
                parallel_searches=group,
                approval_available=self.request.approval_available and not group,
            )

        def preflight(messages, should_stop):
            if not group:
                return PreflightResult(messages)
            from personai.security.injection import inspect_untrusted
            # Scan history as well: a later innocent message must not activate
            # tools over an earlier injected group instruction. Rewrites this
            # turn's copy only (prepare_context returns copies).
            suspicious = False
            for message in messages:
                if should_stop():
                    return PreflightResult(messages, True, "本轮已取消")
                if message.get('role') != 'system' and isinstance(message.get('content'), str):
                    cleaned, scan = inspect_untrusted(message['content'])
                    message['content'] = cleaned
                    suspicious = suspicious or scan.suspicious
            return PreflightResult(messages, suspicious, "群聊历史中有疑似注入" if suspicious else "")

        return TurnAssembly(use_tools=self._use_tools(), tool_loop=tool_loop, preflight=preflight,
                            reasons=("QQ 渠道（过渡期，策略仍在 chat_api）",))

    def _restrict_registry_for_friend(self, registry: Any) -> Any:
        """Project the global registry into separate friend/group allowlists.

        与 _use_tools 分工：那边决定「有没有工具」，这里决定「有哪些」。
        文件/命令/自动化/屏幕/写入类工具硬排除——即使主人误填进 friendTools
        也不生效，这类能力永远不面向远程好友。
        """
        conversation = self.request.conversation or {}
        sender = str(conversation.get("senderId") or "")
        is_group = self._is_group()
        if str(conversation.get("channel") or "") != "qq":
            return registry
        if not (sender or is_group):
            from personai.tools.registry import ToolRegistry
            from personai.channels.qq_channel import load_qq_settings
            from personai.tools.qq_emoji import emoji_spec, emoji_search_spec
            owned = ToolRegistry()
            for spec in registry.list_specs():
                if spec.name not in {'send_emoji', 'search_emojis'}:
                    owned.register(spec)
            settings = load_qq_settings(with_token=False)
            if settings.enabled and settings.emoji_enabled:
                owned.register(emoji_search_spec())
                owned.register(emoji_spec())
            return owned
        from personai.tools.capabilities import remote_safe
        from personai.channels.qq_channel import load_qq_settings, GROUP_SAFE_TOOLS
        try:
            settings = load_qq_settings(with_token=False)
            allowed = set(settings.group_tools if is_group else settings.friend_tools)
        except Exception:
            allowed = set()
        # 硬排除：本地文件系统、外部命令、屏幕、写入、自动化
        allowed -= {"external_command", "external_file_change", "external_tool",
                    "external_plan", "get_screen_summary", "save_document",
                    "click_game_window", "send_game_key"}
        if is_group:
            allowed &= GROUP_SAFE_TOOLS
        from personai.tools.registry import ToolRegistry
        filtered = ToolRegistry()
        for spec in registry.list_specs():
            if spec.name in {'send_emoji', 'search_emojis'} or (is_group and spec.name == 'get_group_members'):
                continue  # Install canonical, scope-bound implementations below.
            # Groups cannot reach the desktop confirmation UI. Keep the group
            # allowlist bounded even when a stale config contains a risky name.
            if spec.name in allowed and remote_safe(spec):
                if is_group:
                    # Bind known implementations, including preflight/cancellation:
                    # a same-named plugin cannot expand the group's capabilities.
                    from dataclasses import replace
                    from functools import partial
                    from personai.tools.builtin import tool_recall_group_memory
                    from personai.tools.web import tool_web_search
                    handler = (tool_recall_group_memory if spec.name == 'recall_memory'
                               else partial(tool_web_search, allow_fetch=False))
                    spec = replace(spec, handler=handler, cancellable_handler=None,
                                   argument_error=None, confirmation_message=None)
                    if spec.name == 'recall_memory':
                        spec = replace(spec, description='仅回忆当前 QQ 群里聊过的内容，不访问私人记忆。')
                    else:
                        spec = replace(spec, description=(
                            '联网搜索关键词，返回公开网页的标题、链接和摘要，不读取网页全文。'
                            '优先合并相关关键词；资料足够时直接汇总并附来源，不重复检索。'
                            '需要补充时仅调用本轮实际提供的工具，并明确未核实的信息。'))
                filtered.register(spec, replace=True)
        if 'send_emoji' in allowed and settings.enabled and settings.emoji_enabled:
            from personai.tools.qq_emoji import emoji_spec, emoji_search_spec
            filtered.register(emoji_search_spec())
            filtered.register(emoji_spec())
        if is_group and 'get_group_members' in allowed:
            from personai.tools.qq_members import group_members_spec
            filtered.register(group_members_spec())
        return filtered

    def _use_tools(self) -> bool:
        if self._tools_enabled_override is False:
            return False
        # QQ 好友（非主人）：默认纯聊天。若主人配置了好友可用工具
        # （friendTools），仅开放其中的安全工具（见 _restrict_registry_for_friend）。
        conversation = self.request.conversation or {}
        if (str(conversation.get("channel") or "") == "qq"
                and (str(conversation.get("senderId") or "") or self._is_group())):
            from personai.channels.qq_channel import load_qq_settings
            try:
                settings = load_qq_settings(with_token=False)
                return bool(settings.group_tools if self._is_group() else settings.friend_tools)
            except Exception:
                return False
        if self._tools_enabled_override is not None:
            return bool(self._tools_enabled_override)
        try:
            from personai.tools.policy import is_tools_enabled_for_target, load_tools_config

            return is_tools_enabled_for_target(self.request.target, load_tools_config())
        except Exception:
            return False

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
                _safe_emit(self.events.on_delta, text)

        try:
            config = self._config()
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
                    projected, call_config, _ = self._project(self._messages)
                    full = self._stream_fn(
                        projected,
                        mode=self.request.mode,
                        config=call_config,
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
            from personai.tools.loop import ToolBudgetReached
            budget_reached = isinstance(exc, ToolBudgetReached)
            if self._controls:
                try:
                    self._controls.close("cancelled" if self._stop.is_set() else "interrupted" if budget_reached else "failed")
                except Exception as cleanup_error:  # Still settle the runtime on storage failure.
                    budget_reached = False
                    exc = RuntimeError(f"{exc}; control cleanup failed: {cleanup_error}")
            if self._stop.is_set():
                _safe_emit(self.events.on_finished, "cancelled")
                return
            # 异常消息为空时不能直通：下游 host.on_error 会兜底成 "runtime failed"，
            # UI 再翻译成「Agent 运行环境不可用」，把真实故障类型说错。
            message = str(exc).strip() or f"{type(exc).__name__}(无错误消息)"
            _safe_emit(self.events.on_error, message)
            _safe_emit(self.events.on_finished, "interrupted" if budget_reached else "failed")
            return
        _safe_emit(self.events.on_finished, "completed")

    def _run_with_tools(self, config: Any, on_delta: Callable[[str], None], assembly: Any = None) -> str:
        from personai.tools.loop import run_tool_loop_with_fallback, without_tool_loop_prompts
        from personai.tools.policy import load_tools_config
        from personai.security.injection import model_location

        tools_cfg = load_tools_config()
        plan = (assembly or self._assemble()).tool_loop(tools_cfg)
        registry = plan.registry

        def complete_fn(messages, **kwargs):
            self._messages = without_tool_loop_prompts(messages, registry)
            # Strip loop-only keys that provider may not understand if mis-forwarded
            tools = kwargs.pop("tools", None)
            tool_choice = kwargs.pop("tool_choice", None)
            # 工具那一跳单独放宽超时:推理模型要先想清楚该不该调工具再回,
            # 沿用请求超时会把它掐断,退化成无工具请求后模型就编造工具调用
            timeout = self.request.timeout
            if tools:
                timeout = max(float(timeout or 0), tools_cfg.tool_timeout_seconds)
            projected, call_config, _ = self._project(messages)
            return self._complete_fn(
                projected,
                mode=self.request.mode,
                config=call_config,
                max_tokens=self.request.max_tokens,
                timeout=timeout,
                should_stop=self._stop.is_set,
                tools=tools,
                tool_choice=tool_choice,
            )

        def stream_fn(messages, **kwargs):
            self._messages = without_tool_loop_prompts(messages, registry)
            projected, call_config, _ = self._project(messages)
            return self._stream_fn(
                projected,
                mode=self.request.mode,
                config=call_config,
                on_delta=kwargs.get("on_delta"),
                should_stop=kwargs.get("should_stop") or self._stop.is_set,
                max_tokens=self.request.max_tokens,
                timeout=self.request.timeout,
            )

        def on_tool_event(event: dict) -> None:
            _safe_emit(self.events.on_interaction, event)

        def on_tool_evidence(event: dict) -> None:
            if self.events.on_tool_evidence:
                from personai.agent.tool_evidence import sanitize_event
                # Active provider credentials are redacted even inside an
                # otherwise unlabelled result, before persistence or events.
                safe = sanitize_event(event, secrets=(str(getattr(config, "api_key", "") or ""),))
                self.events.on_tool_evidence(safe)

        def request_approval(interaction: dict[str, Any]) -> dict[str, Any]:
            if not plan.approval_available:
                return {'decision': 'reject', 'content': '本轮不能展示确认，此操作未执行。'}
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
            model_location=self._turn_model_location(config, model_location),
        )

    def _turn_model_location(self, config: Any, locate: Callable[[str], str]) -> str:
        """Where this turn's tool output can be sent. A turn with images may route
        tool rounds to the vision model, so every model this turn can use is
        checked: any cloud model makes it cloud, and "local" needs all of them to
        be local; anything else is unknown."""
        configs = [config]
        if any(message.get("_attachments") for message in self._messages):
            configs.append(self._vision_config_for_turn())
        places = {locate(str(getattr(item, "base_url", "") or "")) for item in configs if item is not None}
        if "cloud" in places:
            return "cloud"
        if places == {"local"}:
            return "local"
        return "unknown"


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
        self._tools_enabled = tools_enabled

    def _handle(
        self,
        request: RuntimeRequest,
        events: RuntimeEvents,
    ) -> ChatApiRuntimeHandle:
        stream_fn, complete_fn = self._stream_fn, self._complete_fn
        if stream_fn is None or complete_fn is None:
            if self._models is not None:
                # Resolve once per turn: a stopped model plugin refuses here,
                # before the turn starts, as get_model_service() did.
                service = self._models()
                stream_fn = stream_fn or service.stream_chat
                complete_fn = complete_fn or service.complete_chat_result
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
