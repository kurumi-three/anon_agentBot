"""Lifecycle adapter for the Host's existing memory service."""
from personai.plugins.contracts import PluginDependency, PluginManifest
from personai.plugins.core_services import MEMORY, MODELS

MEMORY_PLUGIN_ID = 'builtin.memory'
MEMORY_MANIFEST = PluginManifest(MEMORY_PLUGIN_ID,
    dependencies=(PluginDependency('builtin.model-providers'),),
    requires_services=(MEMORY.name, MODELS.name))


class MemoryPlugin:
    def __init__(self, *, owner_namespace):
        self._owner_namespace = owner_namespace

    def start(self, context):
        memory = context.require(MEMORY)
        context.own('memory-work', memory.stop)
        memory.activate(complete=context.require(MODELS).complete_chat,
                        owner_namespace=self._owner_namespace, should_stop=context.cancelled.is_set)

    def stop(self, context):
        pass  # Jobs are released by the context.own() cleanup registered in start().
