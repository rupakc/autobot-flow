"""Embedding backends: a remote HTTP one (opt in per source) and the built-in hashing one.

Only ``openai-compatible`` sends text off this machine, and only for a source whose config sets
``allow_remote: true``. The API key comes from the environment variable the config names, goes
only to the configured ``base_url``, and is removed from error text.
"""

from __future__ import annotations

import math
import os
from collections.abc import Sequence
from typing import Any

from autobot_flow.adapters.base import ModelError
from autobot_flow.adapters.http import _post_json, _scrub
from autobot_flow.retrieval.dense import Embedder, HashingEmbedder
from autobot_flow.retrieval.types import RetrievalError
from autobot_flow.spec.knowledge import EmbedderConfig

__all__ = ["FastEmbedEmbedder", "OpenAICompatEmbedder", "create_embedder"]

BATCH = 64


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


class OpenAICompatEmbedder:
    """An OpenAI-compatible ``/embeddings`` endpoint. Remote: it receives every chunk and query."""

    name = "openai-compatible"
    remote = True

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None,
        dimensions: int | None = None,
        timeout: float = 60.0,
    ) -> None:
        self._url = base_url.rstrip("/") + "/embeddings"
        self._model = model
        self._key = api_key
        self._requested = dimensions
        self._timeout = timeout
        self.dimensions = dimensions or 0

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), BATCH):
            vectors += self._batch(list(texts[start : start + BATCH]))
        return vectors

    def _batch(self, texts: list[str]) -> list[list[float]]:
        payload: dict[str, Any] = {"model": self._model, "input": texts}
        if self._requested is not None:
            payload["dimensions"] = self._requested
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        try:
            reply = _post_json(
                self._url,
                headers,
                payload,
                provider="embeddings",
                secret=self._key,
                timeout=self._timeout,
            )
        except ModelError as exc:
            raise RetrievalError(
                f"embedding request failed: {_scrub(str(exc), self._key)}"
            ) from None
        return self._vectors(reply, len(texts))

    def _vectors(self, reply: dict[str, Any], count: int) -> list[list[float]]:
        data = reply.get("data")
        if not isinstance(data, list) or len(data) != count:
            raise RetrievalError("the embedding server returned the wrong number of vectors")
        items: dict[int, list[float]] = {}
        for item in data:
            index = item.get("index") if isinstance(item, dict) else None
            vector = item.get("embedding") if isinstance(item, dict) else None
            if (
                not isinstance(index, int)
                or isinstance(index, bool)
                or index in items
                or not 0 <= index < count
                or not isinstance(vector, list)
                or not vector
                or not all(_is_number(x) for x in vector)
            ):
                raise RetrievalError("the embedding server returned a vector that can't be used")
            items[index] = [float(x) for x in vector]
        ordered = [items[i] for i in range(count)]
        size = self.dimensions or len(ordered[0])
        if any(len(vector) != size for vector in ordered):
            raise RetrievalError("the embedding server returned vectors of different lengths")
        self.dimensions = size
        return ordered


class FastEmbedEmbedder:
    """A local embedding model from the optional ``retrieval-local`` extra.

    Text never leaves the machine. The library downloads the model's weights the first time a
    model is used; that download carries no user text.
    """

    name = "fastembed"
    remote = False

    def __init__(self, model: str | None) -> None:
        try:
            from fastembed import TextEmbedding  # optional extra, imported only when used
        except ImportError:
            raise RetrievalError(
                "install the extra: pip install 'autobot-flow[retrieval-local]'"
            ) from None
        try:
            self._model = TextEmbedding(model_name=model) if model else TextEmbedding()
            self.dimensions = len(self.embed(["probe"])[0])
        except Exception as exc:
            raise RetrievalError(
                f"couldn't load the local embedding model ({type(exc).__name__})"
            ) from None

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [[float(x) for x in vector] for vector in self._model.embed(list(texts))]


def create_embedder(config: EmbedderConfig) -> Embedder:
    """Build the embedder a source asks for. Remote ones need ``allow_remote`` (checked in spec)."""
    if config.provider == "hashing":
        return HashingEmbedder(config.dimensions or 256)
    if config.provider == "openai-compatible":
        key = None
        if config.api_key_env is not None:
            key = os.environ.get(config.api_key_env)
            if not key:
                raise RetrievalError(
                    f"the environment variable {config.api_key_env} is not set or is empty"
                )
        assert config.model is not None and config.base_url is not None  # checked in spec
        return OpenAICompatEmbedder(
            base_url=config.base_url,
            model=config.model,
            api_key=key,
            dimensions=config.dimensions,
        )
    return FastEmbedEmbedder(config.model)
