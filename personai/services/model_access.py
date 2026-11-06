"""Transitional global entry to the application's ModelService.

The service is owned by the builtin model-providers plugin; resolving it here
goes through the plugin lifecycle on every call, so a stopped or exiting app
refuses new requests. Living in the services layer keeps the providers package
free of any import back into the application assembly.

New code should receive a ModelService (or its bound method) from its caller
instead of calling this. Remove once the remaining callers are injected.
"""
from __future__ import annotations

from personai.providers.model_service import ModelService


def get_model_service() -> ModelService:
    from personai.services.plugin_host_service import get_application_plugins
    return get_application_plugins().model_service()
