"""Trusted builtin protocol registrations. Saved model entries remain data."""
from personai.plugins.context import PluginContext
from personai.plugins.contracts import PluginManifest
from personai.plugins.core_services import MODELS
from personai.providers.adapters import BuiltinProtocolAdapter

MODEL_PLUGIN_ID = 'builtin.model-providers'
MODEL_MANIFEST = PluginManifest(MODEL_PLUGIN_ID, requires_services=(MODELS.name,))


class ModelProvidersPlugin:
    def start(self, context: PluginContext) -> None:
        service = context.require(MODELS)
        # Registered before individual protocols so partial starts are recoverable.
        context.own('model-requests', service.stop)
        for protocol in ('openai', 'openai-responses', 'anthropic'):
            context.own('protocol:' + protocol, service.register_adapter(BuiltinProtocolAdapter(protocol)))
        service.activate(context.cancelled)

    def stop(self, context: PluginContext) -> None:
        pass
