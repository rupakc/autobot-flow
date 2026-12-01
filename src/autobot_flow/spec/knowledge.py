"""Settings for document search (the ``knowledge`` section). Models only: no I/O happens here."""

from __future__ import annotations

import re
from pathlib import PurePosixPath, PureWindowsPath
from typing import Literal

from pydantic import Field, field_validator, model_validator

from autobot_flow.spec.values import FrozenModel, flow_value_error

__all__ = [
    "HARD_MAX_BYTES",
    "HARD_MAX_FILES",
    "MAX_SOURCES",
    "RETRIEVE_TOOL",
    "ChunkConfig",
    "EmbedderConfig",
    "KnowledgeSource",
]

RETRIEVE_TOOL = "retrieve"
MAX_SOURCES = 8
HARD_MAX_FILES = 2_000
HARD_MAX_BYTES = 100_000_000

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f]")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DEFAULT_INCLUDE = [
    "**/*.md",
    "**/*.markdown",
    "**/*.txt",
    "**/*.rst",
    "**/*.html",
    "**/*.htm",
]


class ChunkConfig(FrozenModel):
    """How documents are cut into passages."""

    max_chars: int = Field(default=1200, ge=200, le=4000)
    overlap_chars: int = Field(default=150, ge=0)

    @model_validator(mode="after")
    def _overlap_fits(self) -> ChunkConfig:
        if self.overlap_chars > self.max_chars // 2:
            raise flow_value_error("must be at most half of max_chars", "overlap_chars")
        return self


class EmbedderConfig(FrozenModel):
    """How passages become vectors. Only ``openai-compatible`` sends text off this machine."""

    provider: Literal["hashing", "openai-compatible", "fastembed"]
    model: str | None = None
    dimensions: int | None = Field(default=None, ge=1, le=4096)
    base_url: str | None = None
    api_key_env: str | None = None
    allow_remote: bool = False

    @property
    def remote(self) -> bool:
        return self.provider == "openai-compatible"

    @field_validator("api_key_env")
    @classmethod
    def _env_name(cls, value: str | None) -> str | None:
        if value is not None and not _ENV_NAME.fullmatch(value):
            raise flow_value_error("must be the name of an environment variable")
        return value

    @model_validator(mode="after")
    def _provider_settings(self) -> EmbedderConfig:
        if self.remote:
            if not self.model:
                raise flow_value_error("is required for openai-compatible", "model")
            if not self.base_url or not self.base_url.startswith(("http://", "https://")):
                raise flow_value_error("must be an http or https URL", "base_url")
            if not self.allow_remote:
                raise flow_value_error(
                    "must be true: this backend sends passages and queries to base_url",
                    "allow_remote",
                )
        else:
            if self.base_url is not None or self.api_key_env is not None:
                raise flow_value_error("only openai-compatible may set base_url or api_key_env")
            if self.allow_remote:
                raise flow_value_error("only a remote embedder may set allow_remote")
        return self


def _check_path(value: str) -> None:
    if not value.strip():
        raise flow_value_error("must not be empty", "path")
    if "\\" in value or _CONTROL.search(value):
        raise flow_value_error("must not hold a backslash or control character", "path")
    if PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute():
        raise flow_value_error("must be relative to the workflow folder", "path")
    if PureWindowsPath(value).drive or ".." in PurePosixPath(value).parts:
        raise flow_value_error("must stay inside the workflow folder", "path")


class KnowledgeSource(FrozenModel):
    """One place the agents may search: a file or folder inside the workflow folder."""

    name: str
    path: str
    description: str = ""
    include: list[str] = Field(default_factory=lambda: list(_DEFAULT_INCLUDE))
    exclude: list[str] = Field(default_factory=list)
    chunk: ChunkConfig = Field(default_factory=ChunkConfig)
    retriever: Literal["lexical", "dense", "hybrid"] = "lexical"
    embedder: EmbedderConfig | None = None
    top_k: int = Field(default=5, ge=1, le=10)
    access: Literal["allow", "ask"] = "allow"
    max_files: int = Field(default=500, ge=1, le=HARD_MAX_FILES)
    max_bytes: int = Field(default=50_000_000, ge=1, le=HARD_MAX_BYTES)

    @field_validator("name")
    @classmethod
    def _name_shape(cls, value: str) -> str:
        if not _NAME.fullmatch(value):
            raise flow_value_error("use letters, digits, _ and -, at most 32 characters")
        return value

    @field_validator("path")
    @classmethod
    def _path_shape(cls, value: str) -> str:
        _check_path(value)
        return value

    @field_validator("include", "exclude")
    @classmethod
    def _patterns(cls, value: list[str]) -> list[str]:
        if any(not item or "\\" in item or _CONTROL.search(item) for item in value):
            raise flow_value_error("patterns must be non-empty and use / separators")
        return value

    @model_validator(mode="after")
    def _retriever_needs(self) -> KnowledgeSource:
        if self.retriever == "lexical" and self.embedder is not None:
            raise flow_value_error("a lexical source must not set an embedder", "embedder")
        if self.retriever != "lexical" and self.embedder is None:
            raise flow_value_error("dense and hybrid sources need an embedder", "embedder")
        return self
