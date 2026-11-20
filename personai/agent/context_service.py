"""Host-owned, provider-neutral turn enrichment, evaluated in runtime workers."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Callable

from personai.agent.runtime import RuntimeRequest
from personai.agent.conversation import tail_history
from personai.prompts.service import PromptService
from personai.prompts.prompt_builder import MAX_DYNAMIC_CONTEXT_CHARS
from personai.common.log import get_logger

_log = get_logger("context_service")


@dataclass(frozen=True)
class PreparedContext:
    messages: list[dict]
    dynamic: str = ''
    # Source priorities and original sizes; model-specific token counts are separate.
    contributions: tuple = ()
    history_range: tuple[int, int] | None = None


def usage_source_for_request(request: RuntimeRequest) -> str:
    channel = str((request.conversation or {}).get("channel") or "")
    if channel == "pet":
        return "desktop"
    return channel if channel in {"desktop", "qq"} else "task"


@contextmanager
def turn_runtime_context(
    request: RuntimeRequest,
    *,
    should_stop: Callable[[], bool] = lambda: False,
):
    """在运行工作线程入口统一绑定用量、记忆召回、学习与工具上下文。"""
    from personai.agent.tool_context import runtime_context as tool_context
    from personai.learning.context import runtime_context as learning_context
    from personai.memory.recall import runtime_context as recall_context
    from personai.metrics.usage import usage_source
    from personai.memory.facts import project_scope
    identity = request.identity
    if identity is None:
        from personai.agent import sessions
        from personai.agent.session_identity import SessionIdentity
        session = sessions.get_session(request.session_id) or {"id": request.session_id}
        identity = SessionIdentity.from_session(session, request.conversation, workspace_root=request.workspace_root)

    with (
        usage_source(usage_source_for_request(request), request.session_id),
        project_scope(identity.fact_scope),
        recall_context(request.session_id, request.conversation, should_stop=should_stop),
        learning_context(
            request.session_id,
            request.turn_id,
            request.conversation,
            should_stop=should_stop,
        ),
        tool_context(request.session_id, request.turn_id, should_stop=should_stop),
    ):
        yield



class ContextService:
    def __init__(self, prompts=None, *, memory=None, max_dynamic_chars=MAX_DYNAMIC_CONTEXT_CHARS):
        from personai.agent.memory_service import MemoryService
        self.memory = memory if memory is not None else MemoryService()
        self.prompts = prompts if prompts is not None else PromptService()
        self.max_dynamic_chars = max(0, int(max_dynamic_chars))

    def prepare(self, request, messages=None, *, config=None, should_stop=lambda: False):
        if should_stop():
            return PreparedContext([dict(m) for m in (request.messages if messages is None else messages)])
        if request.identity and request.identity.restricted:
            identity = request.identity
            profile = {**(request.conversation or {}), 'channel': 'qq',
                       'senderId': identity.sender_id or 'group:' + identity.group_id}
            if identity.group_id:
                profile['groupId'] = identity.group_id
            request = replace(request, conversation=profile)
        with turn_runtime_context(request, should_stop=should_stop):
            return self._assemble(request, request.messages if messages is None else messages,
                                  config=config, should_stop=should_stop)

    def _assemble(self, request, messages, *, config=None, should_stop=lambda: False):
        assembled = [dict(m) for m in messages]
        dynamic = ""
        contributions = []
        history_range = None
        def optional(source, produce):
            if should_stop():
                return ''
            try:
                return str(produce() or '')
            except Exception as exc:
                _log.info('可选上下文 %s 本轮跳过（%s）', source, type(exc).__name__)
                return ''
        if should_stop():
            return PreparedContext(assembled)
        if request.target.get("assistantId") == "pet":
            user_message = next(
                (str(m.get("content") or "") for m in reversed(assembled) if m.get("role") == "user"),
                "",
            )
            history = [m for m in assembled if m.get("role") != "system"]
            dynamic_parts: list[tuple[int, str]] = []
            if request.conversation:
                from personai.desktop.emotion import parse_leading_emotion

                parts = self.prompts.build(user_message, request.conversation)
                prompt = parts.stable
                # base_dynamic 内含时间/长期事实/感知/技能/知识/Pack（已在 8000 字符内收口），
                # 当总长超 12000 字符时，优先保住召回(0)、摘要(1)和学习进度(2)。
                dynamic_parts.append((3, parts.dynamic))
                if not request.preserve_history:
                    history = tail_history(history)
                history = [
                    {**m, "content": parse_leading_emotion(m["content"])[1]}
                    if m.get("role") == "assistant"
                    else m
                    for m in history
                ]
                recall = optional("recall", lambda: self.memory.recall_context(user_message, request.session_id, should_stop=should_stop))
                if recall:
                    dynamic_parts.append((0, recall))
                optional("summary-request", lambda: self.memory.request_summary(
                    request.session_id, config=config, should_stop=should_stop))
                summary = optional("summary", lambda: self.memory.summary_context(
                    request.session_id, should_stop=should_stop))
                if summary:
                    dynamic_parts.append((1, summary))
            else:
                parts = self.prompts.build(user_message)
                prompt = parts.stable
                dynamic_parts.append((3, parts.dynamic))
            from personai.learning.context import context_for_turn as learning_context_for_turn
            from personai.prompts.prompt_builder import (
                budget_dynamic_sections,
            )

            restricted = bool(request.identity and request.identity.restricted) or (request.conversation or {}).get("channel") == "qq" and bool((request.conversation or {}).get("senderId") or (request.conversation or {}).get("groupId"))
            learning = "" if restricted or should_stop() else optional("learning", lambda: learning_context_for_turn(user_message))
            if learning:
                dynamic_parts.append((2, learning))
            assembled = [
                {"role": "system", "content": prompt},
                *history,
            ]
            history_range = (1, len(assembled))
            contributions = [(priority, len(text)) for priority, text in dynamic_parts]
            dynamic = budget_dynamic_sections(dynamic_parts, max_chars=self.max_dynamic_chars)
            if dynamic:
                assembled.append({"role": "user", "content": dynamic})

        from personai.agent.contract import contract_prompt
        from personai.agent.planning import plan_prompt

        contract_text = contract_prompt(request.task_contract)
        approved_text = plan_prompt(request.approved_plan)
        if approved_text:
            contract_text += "\n\n" + approved_text
        if contract_text:
            if assembled and assembled[0].get("role") == "system":
                assembled[0] = {
                    **assembled[0],
                    "content": str(assembled[0].get("content") or "") + "\n\n" + contract_text,
                }
            else:
                assembled.insert(0, {"role": "system", "content": contract_text})
        return PreparedContext(assembled, dynamic, tuple(contributions), history_range)
