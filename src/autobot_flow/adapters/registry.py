"""Pick a model connection from a ``provider:model`` string."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from typing import Literal

from autobot_flow.adapters.base import Model, ModelError
from autobot_flow.adapters.commands import COMMANDS, CommandModel
from autobot_flow.adapters.http import AnthropicModel, OpenAICompatModel

__all__ = ["ProviderStatus", "available", "create_model"]

BASE_URL_VAR = "AUTOBOT_FLOW_BASE_URL"
API_KEY_VAR = "AUTOBOT_FLOW_API_KEY"


@dataclass(frozen=True)
class ProviderStatus:
    """Whether a provider can be used here. Only environment variables and installed commands
    are checked; no provider is called and no key is returned."""

    name: str
    kind: Literal["api", "command"]
    ready: bool
    hint: str


@dataclass(frozen=True)
class _Api:
    base_url: str | None  # None: the user gives it in AUTOBOT_FLOW_BASE_URL
    key_var: str | None
    key_required: bool
    json_mode: bool  # documented JSON mode that needs no schema


_APIS: dict[str, _Api] = {
    "openai": _Api("https://api.openai.com/v1", "OPENAI_API_KEY", True, True),
    "gemini": _Api(
        "https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY", True, False
    ),
    "deepseek": _Api("https://api.deepseek.com", "DEEPSEEK_API_KEY", True, True),
    "qwen": _Api(None, "DASHSCOPE_API_KEY", True, True),
    "openai-compatible": _Api(None, API_KEY_VAR, False, False),
}
_UNAVAILABLE = {
    "perplexity": "unavailable: its chat completions API is documented to end on 2026-09-27 "
    "and the replacement is not OpenAI-compatible (see docs/models.md)",
    "opencode": "unavailable: not supported yet (see docs/models.md)",
}


def _split(spec: str) -> tuple[str, str]:
    provider, sep, model = spec.partition(":")
    if not sep or not provider or not model:
        raise ModelError(
            f"model {spec!r} must look like provider:model, for example openai:<model-name>"
        )
    return provider, model


def create_model(spec: str) -> Model:
    """Make a model from ``provider:model``. Only the first colon splits the name."""
    provider, model = _split(spec)
    if provider in _UNAVAILABLE:
        raise ModelError(f"{provider} is {_UNAVAILABLE[provider]}")
    if provider == "anthropic":
        key = os.environ.get("ANTHROPIC_API_KEY", "")
        if not key:
            raise ModelError("anthropic needs ANTHROPIC_API_KEY. Set it in your environment.")
        return AnthropicModel(spec, model, key)
    if provider in _APIS:
        api = _APIS[provider]
        base = api.base_url or os.environ.get(BASE_URL_VAR, "")
        if not base:
            raise ModelError(f"{provider} needs {BASE_URL_VAR}, the server's base URL. Set it.")
        if not base.startswith(("http://", "https://")):
            raise ModelError(f"{BASE_URL_VAR} must start with http:// or https://")
        key = os.environ.get(api.key_var, "") if api.key_var else ""
        if api.key_required and not key:
            raise ModelError(f"{provider} needs {api.key_var}. Set it in your environment.")
        return OpenAICompatModel(
            spec,
            model,
            provider=provider,
            base_url=base,
            api_key=key or None,
            json_mode=api.json_mode,
        )
    if provider in COMMANDS:
        command = COMMANDS[provider]
        path = shutil.which(command.exe)
        if path is None:
            raise ModelError(
                f"{provider} needs the '{command.exe}' command on your PATH. Install it first."
            )
        return CommandModel(spec, command, model, path)
    known = ", ".join(sorted([*_APIS, "anthropic", *COMMANDS]))
    raise ModelError(f"unknown provider {provider!r}. Use one of: {known}")


def available() -> list[ProviderStatus]:
    """List every provider with whether it looks ready. Never calls a provider."""
    env = os.environ
    out = [
        ProviderStatus(
            "anthropic",
            "api",
            bool(env.get("ANTHROPIC_API_KEY")),
            "ready" if env.get("ANTHROPIC_API_KEY") else "set ANTHROPIC_API_KEY",
        )
    ]
    for name, api in _APIS.items():
        needs = [v for v in (BASE_URL_VAR if api.base_url is None else None, api.key_var) if v]
        missing = [v for v in needs if not env.get(v) and (v != api.key_var or api.key_required)]
        hint = "ready" if not missing else "set " + " and ".join(missing)
        out.append(ProviderStatus(name, "api", not missing, hint))
    for name, why in _UNAVAILABLE.items():
        out.append(ProviderStatus(name, "command" if name == "opencode" else "api", False, why))
    for name, command in COMMANDS.items():
        found = shutil.which(command.exe) is not None
        out.append(
            ProviderStatus(name, "command", found, "ready" if found else f"install '{command.exe}'")
        )
    return out
