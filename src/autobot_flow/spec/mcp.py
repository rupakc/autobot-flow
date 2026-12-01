"""Settings for MCP servers a workflow may use. Models only: nothing here imports ``mcp``."""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, JsonValue, field_validator, model_validator

from autobot_flow.spec.values import FrozenModel, digest, flow_value_error

__all__ = [
    "SERVER_NAME",
    "McpCatalog",
    "McpFacts",
    "McpServer",
    "McpServerPin",
    "McpToolDef",
    "tool_digest",
    "transport_digest",
]

SERVER_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_HEADER_NAME = re.compile(r"[A-Za-z0-9-]+")
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


class McpFacts(FrozenModel):
    """What the user declares about a tool: whether it changes things and how risky it is."""

    effect: Literal["read", "change"] | None = None
    risk: Literal["low", "high"] | None = None


def _check_url(value: str) -> None:
    try:
        parts = urlsplit(value)
        host = parts.hostname
        parts.port  # noqa: B018 - raises ValueError for a bad port
    except ValueError:
        raise flow_value_error("must be a valid URL", "url") from None
    if value != value.strip() or any(ch.isspace() or ord(ch) < 32 for ch in value):
        raise flow_value_error("must not contain spaces or control characters", "url")
    if not host or parts.username is not None or parts.password is not None:
        raise flow_value_error("must name a host and carry no credentials", "url")
    if parts.scheme == "https":
        return
    if parts.scheme == "http" and host in _LOCAL_HOSTS:
        return
    raise flow_value_error("must be https (http only for localhost)", "url")


class McpServer(FrozenModel):
    """One MCP server: a local command or a remote URL. Secrets are named, never stored."""

    command: list[str] | None = None
    url: str | None = None
    cwd: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    env_from: list[str] = Field(default_factory=list)
    headers_from: dict[str, str] = Field(default_factory=dict)
    timeout: float = 120.0
    expose: list[str] = Field(default_factory=lambda: ["*"])
    facts: dict[str, McpFacts] = Field(default_factory=dict)

    @field_validator("timeout")
    @classmethod
    def _timeout_range(cls, value: float) -> float:
        if not 0 < value <= 3600:
            raise flow_value_error("must be above 0 and at most 3600 seconds")
        return value

    @field_validator("expose")
    @classmethod
    def _expose_not_empty(cls, value: list[str]) -> list[str]:
        if not value:
            raise flow_value_error("must not be empty")
        return value

    @field_validator("env_from")
    @classmethod
    def _env_names(cls, value: list[str]) -> list[str]:
        if not all(_ENV_NAME.fullmatch(name) for name in value):
            raise flow_value_error("must hold environment variable names")
        return value

    @field_validator("headers_from")
    @classmethod
    def _header_names(cls, value: dict[str, str]) -> dict[str, str]:
        if not all(_HEADER_NAME.fullmatch(name) for name in value):
            raise flow_value_error("header names may use letters, digits and -", "<key>")
        if not all(_ENV_NAME.fullmatch(name) for name in value.values()):
            raise flow_value_error("must name environment variables")
        return value

    @model_validator(mode="after")
    def _one_kind(self) -> McpServer:
        if (self.command is None) == (self.url is None):
            raise flow_value_error("set exactly one of command or url")
        if self.command is not None:
            if not self.command or not all(self.command):
                raise flow_value_error("must be a non-empty list of non-empty items", "command")
            if self.headers_from:
                raise flow_value_error("not allowed for a command server", "headers_from")
        if self.url is not None:
            _check_url(self.url)
            if self.env or self.env_from or self.cwd is not None:
                raise flow_value_error("env, env_from and cwd are only for command servers")
        return self


class McpToolDef(FrozenModel):
    """One pinned tool: what the server said about it, and a digest of the parts that matter."""

    name: str
    description: str = ""
    input_schema: dict[str, JsonValue] = Field(default_factory=dict)
    annotations: dict[str, JsonValue] = Field(default_factory=dict)
    digest: str


class McpServerPin(FrozenModel):
    """A server's pinned transport digest and the tools it offered when pinned."""

    transport: str
    tools: list[McpToolDef] = Field(default_factory=list)


class McpCatalog(FrozenModel):
    """The lock file: every pinned server. ``schema_version`` must be 1."""

    schema_version: int = 1
    servers: dict[str, McpServerPin] = Field(default_factory=dict)

    @field_validator("schema_version")
    @classmethod
    def _version_is_one(cls, value: int) -> int:
        if value != 1:
            raise flow_value_error("only lock version 1 is supported")
        return value


def tool_digest(name: str, description: str, input_schema: dict[str, JsonValue]) -> str:
    """A digest of what a model sees of a tool: its name, description and input schema."""
    return digest({"name": name, "description": description, "input_schema": input_schema})


def transport_digest(server: McpServer) -> str:
    """A digest of how a server is reached. Timeout, expose and facts may change freely."""
    return digest(
        {
            "command": list(server.command) if server.command is not None else None,
            "url": server.url,
            "cwd": server.cwd,
            "env": dict(server.env),
            "env_from": list(server.env_from),
            "headers_from": dict(server.headers_from),
        }
    )
