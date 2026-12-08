"""Typed service names, with no runtime imports or service construction."""
from __future__ import annotations
from typing import TYPE_CHECKING
from .services import ServiceKey

if TYPE_CHECKING:
    from personai.agent.host import AgentHost
    from personai.agent.context_service import ContextService
    from personai.tools.policy_engine import PolicyEngine
    from personai.providers.model_service import ModelService
    from personai.agent.memory_service import MemoryService

AGENT_HOST: ServiceKey[AgentHost] = ServiceKey('host.agent')
CONTEXT: ServiceKey[ContextService] = ServiceKey('host.context')
POLICY: ServiceKey[PolicyEngine] = ServiceKey('host.policy')

MODELS: ServiceKey[ModelService] = ServiceKey('host.models')

MEMORY: ServiceKey[MemoryService] = ServiceKey('host.memory')
