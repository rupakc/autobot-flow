"""Cut a document into passages: by heading, then paragraph, packed up to a size limit."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from autobot_flow.retrieval.text import html_to_text, normalize
from autobot_flow.retrieval.types import Chunk

__all__ = ["Kind", "chunk_document"]

Kind = Literal["markdown", "text", "html"]

_HEADING = re.compile(r"(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_FENCE = ("```", "~~~")
_JOIN = "\n\n"


@dataclass(frozen=True)
class _Unit:
    """A paragraph, or a piece of an oversize paragraph, with its line range."""

    text: str
    start: int
    end: int


@dataclass
class _Section:
    heading: str
    units: list[_Unit]


def _sections(text: str, headings: bool) -> list[_Section]:
    sections = [_Section("", [])]
    stack: list[tuple[int, str]] = []
    lines: list[str] = []
    first = 0
    in_fence = False

    def close(last: int) -> None:
        body = "\n".join(lines).strip()
        if body:
            sections[-1].units.append(_Unit(body, first, last))
        lines.clear()

    for number, raw in enumerate(text.split("\n"), start=1):
        line = raw.rstrip()
        if headings and line.lstrip().startswith(_FENCE):
            in_fence = not in_fence
        match = None if in_fence or not headings else _HEADING.fullmatch(line)
        if match:
            close(number - 1)
            level = len(match.group(1))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, match.group(2)))
            sections.append(_Section(" > ".join(title for _, title in stack), []))
        elif not line.strip() and not in_fence:
            close(number - 1)
        else:
            if not lines:
                first = number
            lines.append(line)
    close(len(text.split("\n")))
    return [section for section in sections if section.units]


def _split_words(text: str, limit: int) -> list[str]:
    pieces: list[str] = []
    current = ""
    for word in text.split():
        while len(word) > limit:
            if current:
                pieces.append(current)
                current = ""
            pieces.append(word[:limit])
            word = word[limit:]
        if current and len(current) + 1 + len(word) > limit:
            pieces.append(current)
            current = word
        else:
            current = f"{current} {word}" if current else word
    pieces.append(current)  # callers pass text with at least one word
    return pieces


def _split_unit(unit: _Unit, limit: int) -> list[_Unit]:
    if len(unit.text) <= limit:
        return [unit]
    parts: list[str] = []
    current = ""
    for sentence in _SENTENCE_END.split(unit.text):
        if len(sentence) > limit:
            if current:
                parts.append(current)
                current = ""
            parts.extend(_split_words(sentence, limit))
        elif current and len(current) + 1 + len(sentence) > limit:
            parts.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}" if current else sentence
    if current:
        parts.append(current)
    return [_Unit(part, unit.start, unit.end) for part in parts]


def _size(units: list[_Unit]) -> int:
    return sum(len(unit.text) for unit in units) + len(_JOIN) * max(0, len(units) - 1)


def _pack(units: list[_Unit], limit: int, overlap: int) -> list[list[_Unit]]:
    """Greedy packing. A chunk starts with trailing paragraphs of the one before, up to overlap."""
    chunks: list[list[_Unit]] = []
    index = 0
    carry: list[_Unit] = []
    while index < len(units):
        current = list(carry)
        while current and _size([*current, units[index]]) > limit:
            current.pop(0)  # make room; every unit alone fits, so progress is guaranteed
        while index < len(units) and _size([*current, units[index]]) <= limit:
            current.append(units[index])
            index += 1
        chunks.append(current)
        carry = []
        for unit in reversed(current):
            if _size([unit, *carry]) > overlap:
                break
            carry.insert(0, unit)
        if len(carry) == len(current):
            carry = carry[1:]  # never repeat a whole chunk
    return chunks


def chunk_document(
    path: str, text: str, kind: Kind, *, max_chars: int, overlap_chars: int
) -> list[Chunk]:
    """Passages in document order. No chunk is longer than ``max_chars``."""
    body = html_to_text(text) if kind == "html" else text
    body = normalize(body)
    numbered = kind != "html"
    chunks: list[Chunk] = []
    for section in _sections(body, headings=kind != "text"):
        units = [piece for unit in section.units for piece in _split_unit(unit, max_chars)]
        for group in _pack(units, max_chars, overlap_chars):
            chunks.append(
                Chunk(
                    f"{path}#{len(chunks) + 1}",
                    path,
                    section.heading,
                    _JOIN.join(unit.text for unit in group),
                    group[0].start if numbered else None,
                    group[-1].end if numbered else None,
                )
            )
    return chunks
