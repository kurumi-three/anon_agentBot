"""Tutti-style prompt protocols for internal Agent collaboration."""
from __future__ import annotations

from functools import lru_cache
from importlib.resources import files
from string import Template


PROTOCOL_NAMES = frozenset(
    {
        "base-agent",
        "coordinator",
        "worker",
        "handoff",
        "final-delivery",
    }
)


class PromptProtocolError(RuntimeError):
    """Raised when a required protocol template cannot be loaded or rendered."""


def _text(value: object, fallback: str = "") -> str:
    rendered = str(value or "").strip()
    return rendered or fallback


@lru_cache(maxsize=None)
def load_protocol(name: str) -> str:
    protocol_name = str(name or "").strip()
    if protocol_name not in PROTOCOL_NAMES:
        raise PromptProtocolError(f"Unknown prompt protocol: {protocol_name or '<empty>'}")
    try:
        content = (
            files(__package__)
            .joinpath(f"{protocol_name}.md")
            .read_text(encoding="utf-8")
        )
    except (FileNotFoundError, OSError) as exc:
        raise PromptProtocolError(
            f"Prompt protocol is unavailable: {protocol_name}"
        ) from exc
    if not content.strip():
        raise PromptProtocolError(f"Prompt protocol is empty: {protocol_name}")
    return content.strip()


def render_protocol(name: str, **values: object) -> str:
    template = Template(load_protocol(name))
    normalized = {key: str(value or "") for key, value in values.items()}
    try:
        rendered = template.substitute(normalized)
    except (KeyError, ValueError) as exc:
        raise PromptProtocolError(
            f"Prompt protocol render failed for {name}: {exc}"
        ) from exc
    return rendered.strip()


def _join(*parts: str) -> str:
    return "\n\n".join(part.strip() for part in parts if part and part.strip())


def base_agent_protocol(
    *,
    agent_role: str,
    session_kind: str,
    session_id: str = "",
) -> str:
    return render_protocol(
        "base-agent",
        agent_role=_text(agent_role, "worker"),
        session_kind=_text(session_kind, "agent"),
        session_id=_text(session_id, "由运行时创建"),
    )


def handoff_contract(
    *,
    source_session_id: str = "",
    root_session_id: str = "",
    target_name: str = "",
) -> str:
    return render_protocol(
        "handoff",
        source_session_id=_text(source_session_id, "当前会话"),
        root_session_id=_text(root_session_id, source_session_id or "当前会话"),
        target_name=_text(target_name, "由协调器选择的目标 Agent"),
    )


def build_coordinator_prompt(
    *,
    session_kind: str,
    objective: str,
    roster: str,
    limits: str,
    phase_rules: str,
    response_contract: str,
    session_id: str = "",
    prior_knowledge: str = "",
) -> str:
    base = base_agent_protocol(
        agent_role="coordinator",
        session_kind=session_kind,
        session_id=session_id,
    )
    contract = handoff_contract(
        source_session_id=session_id,
        root_session_id=session_id,
    )
    body = render_protocol(
        "coordinator",
        objective=_text(objective),
        roster=_text(roster, "（没有可用 Agent）"),
        limits=_text(limits),
        phase_rules=_text(phase_rules),
        handoff_contract=contract,
        prior_knowledge=_text(prior_knowledge, "（无历史参考）"),
        response_contract=_text(response_contract),
    )
    return _join(base, body)


def build_worker_prompt(
    *,
    session_kind: str,
    agent_name: str,
    work_profile: str,
    objective: str,
    peers: str,
    assignment: str,
    output_contract: str,
    session_id: str = "",
    prior_knowledge: str = "",
) -> str:
    base = base_agent_protocol(
        agent_role="worker",
        session_kind=session_kind,
        session_id=session_id,
    )
    contract = handoff_contract(
        source_session_id=session_id,
        root_session_id=session_id,
        target_name=agent_name,
    )
    body = render_protocol(
        "worker",
        agent_name=_text(agent_name, "能力帮手"),
        work_profile=_text(work_profile, "职责：按目标和约束完成分配的工作"),
        objective=_text(objective),
        peers=_text(peers, "（无）"),
        assignment=_text(assignment),
        handoff_contract=contract,
        prior_knowledge=_text(prior_knowledge, "（无历史参考）"),
        output_contract=_text(output_contract),
    )
    return _join(base, body)


def build_handoff_prompt(
    *,
    source_session_id: str,
    root_session_id: str,
    target_name: str,
) -> str:
    base = base_agent_protocol(
        agent_role="handoff-target",
        session_kind="handoff",
        session_id=root_session_id or source_session_id,
    )
    return _join(
        base,
        handoff_contract(
            source_session_id=source_session_id,
            root_session_id=root_session_id,
            target_name=target_name,
        ),
    )


def build_final_delivery_contract(
    *,
    topic: str,
    delivery_kind: str,
    delivery_rule: str,
    output_contract: str,
    session_id: str = "",
    prior_knowledge: str = "",
) -> str:
    return render_protocol(
        "final-delivery",
        session_id=_text(session_id, "当前会话"),
        delivery_kind=_text(delivery_kind, "agent"),
        topic=_text(topic),
        delivery_rule=_text(delivery_rule),
        prior_knowledge=_text(prior_knowledge, "（无历史参考）"),
        output_contract=_text(output_contract),
    )
