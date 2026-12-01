"""Model connections over HTTP, using only the standard library."""

from __future__ import annotations

import asyncio
import json
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from decimal import Decimal
from email.message import Message as HeaderMessage
from typing import Any
from urllib.parse import urlsplit

from autobot_flow.adapters.base import Completion, Message, ModelError

__all__ = ["AnthropicModel", "OpenAICompatModel", "PerplexityModel"]

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2026-10-21"
# The Messages API requires max_tokens. This is a ceiling, not a model choice; a reply that hits it
# is reported as cut off.
ANTHROPIC_MAX_TOKENS = 16000

PERPLEXITY_URL = "https://api.perplexity.ai/v1/agent"

_RETRY_STATUS = frozenset({408, 409, 429})
_MAX_RETRIES = 2
_BACKOFF = 0.5  # seconds, doubled after each failed attempt; tests set it to 0
_MAX_RETRY_AFTER = 30.0


class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    """Follow only 307/308 redirects that stay on the same scheme, host and port."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: HeaderMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if code in (307, 308) and (old.scheme, old.hostname, old.port) == (
            new.scheme,
            new.hostname,
            new.port,
        ):
            return urllib.request.Request(
                newurl, data=req.data, headers=dict(req.header_items()), method=req.get_method()
            )
        return None


def _scrub(text: str, secret: str | None) -> str:
    if secret:
        text = text.replace(secret, "[hidden]")
    return text


def _error_text(body: bytes, secret: str | None) -> str:
    text = body.decode("utf-8", "replace").strip()
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict):
        err = data.get("error", data)
        if isinstance(err, dict) and isinstance(err.get("message"), str):
            text = err["message"]
        elif isinstance(err, str):
            text = err
        elif isinstance(data.get("message"), str):
            text = data["message"]
    return _scrub(text, secret)[:300] or "no details"


def _retry_after(headers: HeaderMessage) -> float | None:
    try:
        value = float(headers.get("Retry-After", ""))
    except ValueError:
        return None
    return max(0.0, min(value, _MAX_RETRY_AFTER))


def _post_json(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    *,
    provider: str,
    secret: str | None,
    timeout: float,
) -> dict[str, Any]:
    """POST JSON and return the decoded JSON object. Blocking; run it in a thread."""
    data = json.dumps(payload).encode("utf-8")
    all_headers = {**headers, "Content-Type": "application/json"}
    opener = urllib.request.build_opener(_SameHostRedirect)
    deadline = time.monotonic() + timeout
    for attempt in range(_MAX_RETRIES + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ModelError(f"{provider} timed out after {timeout:g}s", retryable=True)
        request = urllib.request.Request(url, data=data, headers=all_headers, method="POST")
        wait = _BACKOFF * 2**attempt
        try:
            with opener.open(request, timeout=remaining) as response:
                raw = response.read()
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError("not an object")
            return result
        except urllib.error.HTTPError as exc:
            status = exc.code
            if 300 <= status < 400:
                raise ModelError(
                    f"{provider} answered HTTP {status} with a redirect that was not followed "
                    "(redirects to another host are refused). Check the base URL."
                ) from None
            retryable = status in _RETRY_STATUS or status >= 500
            error = ModelError(
                f"{provider} returned HTTP {status}: {_error_text(exc.read(), secret)}",
                retryable=retryable,
            )
            if not retryable or attempt == _MAX_RETRIES:
                raise error from None
            after = _retry_after(exc.headers)
            wait = wait if after is None else after
        except TimeoutError:
            raise ModelError(f"{provider} timed out after {timeout:g}s", retryable=True) from None
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise ModelError(
                    f"{provider} timed out after {timeout:g}s", retryable=True
                ) from None
            if attempt == _MAX_RETRIES:
                raise ModelError(
                    f"could not reach {provider}: {_scrub(str(exc.reason), secret)}", retryable=True
                ) from None
        except ConnectionError as exc:
            if attempt == _MAX_RETRIES:
                raise ModelError(
                    f"connection to {provider} failed: {type(exc).__name__}", retryable=True
                ) from None
        except ValueError:
            raise ModelError(f"{provider} sent a reply that is not a JSON object") from None
        time.sleep(wait)
    raise AssertionError("unreachable")  # pragma: no cover


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class AnthropicModel:
    """The Anthropic Messages API."""

    def __init__(self, name: str, model: str, api_key: str) -> None:
        self.name = name
        self._model = model
        self._key = api_key

    async def complete(
        self, messages: Sequence[Message], *, json_output: bool = False, timeout: float = 300.0
    ) -> Completion:
        # No JSON mode here: Anthropic's needs a schema, so the prompt has to ask for JSON.
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        payload: dict[str, Any] = {
            "model": self._model,
            "max_tokens": ANTHROPIC_MAX_TOKENS,
            "messages": [
                {"role": m.role, "content": m.content} for m in messages if m.role != "system"
            ],
        }
        if system:
            payload["system"] = system
        headers = {"x-api-key": self._key, "anthropic-version": ANTHROPIC_VERSION}
        data = await asyncio.to_thread(
            _post_json,
            ANTHROPIC_URL,
            headers,
            payload,
            provider="anthropic",
            secret=self._key,
            timeout=timeout,
        )
        stop = data.get("stop_reason")
        if stop == "refusal":
            raise ModelError("anthropic refused to answer this request")
        if stop not in ("end_turn", "stop_sequence"):
            hint = " (cut off: the reply hit the length limit)" if stop == "max_tokens" else ""
            raise ModelError(f"anthropic stopped early with stop_reason={stop!r}{hint}")
        blocks = data.get("content")
        text = "".join(
            b["text"]
            for b in (blocks if isinstance(blocks, list) else [])
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
        )
        if not text.strip():
            raise ModelError("anthropic returned an empty reply")
        usage = data.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        parts = [
            _int(usage.get(k))
            for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        ]
        input_tokens = _int(usage.get("input_tokens"))
        if input_tokens is not None:
            input_tokens += sum(p or 0 for p in parts[1:])
        model = data.get("model")
        return Completion(
            text=text,
            model=model if isinstance(model, str) else self._model,
            input_tokens=input_tokens,
            output_tokens=_int(usage.get("output_tokens")),
        )


class OpenAICompatModel:
    """An OpenAI-compatible ``/chat/completions`` endpoint."""

    def __init__(
        self,
        name: str,
        model: str,
        *,
        provider: str,
        base_url: str,
        api_key: str | None,
        json_mode: bool,
    ) -> None:
        self.name = name
        self._model = model
        self._provider = provider
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._key = api_key
        self._json_mode = json_mode

    async def complete(
        self, messages: Sequence[Message], *, json_output: bool = False, timeout: float = 300.0
    ) -> Completion:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
        }
        if json_output and self._json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        data = await asyncio.to_thread(
            _post_json,
            self._url,
            headers,
            payload,
            provider=self._provider,
            secret=self._key,
            timeout=timeout,
        )
        p = self._provider
        choices = data.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices else None
        message = choice.get("message") if isinstance(choice, dict) else None
        if not isinstance(message, dict) or choice is None:
            raise ModelError(f"{p} reply has no choices[0].message")
        if message.get("refusal"):
            raise ModelError(f"{p} refused to answer this request")
        finish = choice.get("finish_reason")
        if finish == "length":
            raise ModelError(f"{p} reply was cut off (finish_reason=length)")
        if finish not in ("stop", None):
            raise ModelError(f"{p} stopped early with finish_reason={finish!r}")
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ModelError(f"{p} returned an empty reply")
        usage = data.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        model = data.get("model")
        return Completion(
            text=content,
            model=model if isinstance(model, str) else self._model,
            input_tokens=_int(usage.get("prompt_tokens")),
            output_tokens=_int(usage.get("completion_tokens")),
        )


class PerplexityModel:
    """The Perplexity Agent API (``POST /v1/agent``). No tools are sent, so it answers as a
    plain text model; the docs describe web search as opt-in."""

    def __init__(self, name: str, model: str, api_key: str) -> None:
        self.name = name
        self._model = model
        self._key = api_key

    async def complete(
        self, messages: Sequence[Message], *, json_output: bool = False, timeout: float = 300.0
    ) -> Completion:
        # No JSON mode here: Perplexity's only one needs a schema, so the prompt has to ask.
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        payload: dict[str, Any] = {
            "model": self._model,
            "input": [
                {"type": "message", "role": m.role, "content": m.content}
                for m in messages
                if m.role != "system"
            ],
            "store": False,
        }
        if system:
            payload["instructions"] = system
        data = await asyncio.to_thread(
            _post_json,
            PERPLEXITY_URL,
            {"Authorization": f"Bearer {self._key}"},
            payload,
            provider="perplexity",
            secret=self._key,
            timeout=timeout,
        )
        status = data.get("status")
        error = data.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            raise ModelError(f"perplexity failed: {_scrub(error['message'], self._key)[:300]}")
        if status == "incomplete":
            raise ModelError("perplexity reply was cut off (status=incomplete)")
        if status != "completed":
            raise ModelError(f"perplexity did not finish: status={status!r}")
        parts: list[str] = []
        output = data.get("output")
        for item in output if isinstance(output, list) else []:
            if not isinstance(item, dict) or item.get("type") != "message":
                continue
            if item.get("status") == "incomplete":
                raise ModelError("perplexity reply was cut off (message status=incomplete)")
            content = item.get("content")
            for part in content if isinstance(content, list) else []:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "refusal":
                    raise ModelError("perplexity refused to answer this request")
                if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                    parts.append(part["text"])
        text = "".join(parts)
        if not text.strip():
            raise ModelError("perplexity returned an empty reply")
        usage = data.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        cost = usage.get("cost")
        total = cost.get("total_cost") if isinstance(cost, dict) else None
        model = data.get("model")
        return Completion(
            text=text,
            model=model if isinstance(model, str) else self._model,
            input_tokens=_int(usage.get("input_tokens")),
            output_tokens=_int(usage.get("output_tokens")),
            cost_usd=Decimal(str(total))
            if isinstance(total, (int, float)) and not isinstance(total, bool)
            else None,
        )
