"""First-run decisions and persistence without Qt dependencies."""

from __future__ import annotations

import importlib.util
import os
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from personai.config import load_app_config
from personai.common.storage import serialized_app_config
from personai.common.settings_store import load_provider_settings, load_vision_settings, save_provider_settings, save_vision_settings


@dataclass(frozen=True)
class OptionalCapabilities:
    speech_input: bool
    speech_output: bool
    vision: bool


def _module_exists(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def detect_optional_capabilities(
    module_exists: Callable[[str], bool] = _module_exists,
) -> OptionalCapabilities:
    """Report optional features that can actually start in this environment."""

    return OptionalCapabilities(
        speech_input=module_exists("sherpa_onnx"),
        speech_output=module_exists("edge_tts"),
        vision=module_exists("mss") and module_exists("PIL"),
    )


def has_usable_provider(providers: Sequence[Mapping[str, Any]]) -> bool:
    """A local OpenAI-compatible endpoint is valid without an API key."""

    return any(
        bool(provider.get("enabled", True))
        and bool(str(provider.get("baseUrl") or "").strip())
        and bool(str(provider.get("model") or "").strip())
        for provider in providers
    )


def first_run_needed(
    *,
    app_config: Mapping[str, Any] | None = None,
    providers: Sequence[Mapping[str, Any]] | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return whether the setup wizard should be shown for this profile."""

    config = load_app_config() if app_config is None else app_config
    if config.get("firstRunCompleted") is True:
        return False

    if providers is None:
        providers = load_provider_settings().providers
    if has_usable_provider(providers):
        return False

    environment = os.environ if env is None else env
    if environment.get("AI_BASE_URL") and environment.get("AI_MODEL"):
        return False
    return True


@serialized_app_config
def complete_first_run(
    *,
    provider: Mapping[str, Any] | None,
    speech_input_enabled: bool,
    speech_output_enabled: bool,
    vision_enabled: bool,
) -> None:
    """Persist the wizard choices through the normal settings stores."""

    settings = load_provider_settings()
    selected_id = settings.selected_provider_id
    if provider is not None:
        item = dict(provider)
        provider_id = str(item.get("id") or "")
        if not provider_id:
            raise ValueError("Provider is missing an id.")
        replaced = False
        for index, existing in enumerate(settings.providers):
            if str(existing.get("id") or "") == provider_id:
                settings.providers[index] = item
                replaced = True
                break
        if not replaced:
            settings.providers.append(item)
        selected_id = provider_id

    settings.selected_provider_id = selected_id
    settings.app_config["firstRunCompleted"] = True
    settings.app_config["speechInputEnabled"] = bool(speech_input_enabled)
    settings.app_config["voiceEnabled"] = bool(speech_output_enabled)
    save_provider_settings(settings)

    vision = load_vision_settings()
    vision["enabled"] = bool(vision_enabled)
    if vision_enabled and selected_id:
        vision["vision_provider_id"] = selected_id
    save_vision_settings(vision)
