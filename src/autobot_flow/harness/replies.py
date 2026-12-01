"""Read a JSON object from a model's reply."""

from __future__ import annotations

import json
from typing import cast

from pydantic import JsonValue

__all__ = ["parse_object"]


def parse_object(text: str) -> dict[str, JsonValue]:
    """Return the only JSON object in a reply. A code fence or text around it is fine."""
    decoder = json.JSONDecoder()
    found: list[dict[str, JsonValue]] = []
    position = 0
    while (start := text.find("{", position)) >= 0:
        try:
            value, end = decoder.raw_decode(text, start)
        except (json.JSONDecodeError, RecursionError):
            position = start + 1
            continue
        if isinstance(value, dict):
            found.append(cast("dict[str, JsonValue]", value))
        position = end
    if len(found) != 1:
        raise ValueError(f"expected exactly one JSON object, but found {len(found)}")
    return found[0]
