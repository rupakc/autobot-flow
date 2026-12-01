"""LangChainModel: usage, cost, errors and timeouts."""

from __future__ import annotations

import asyncio
import types
from decimal import Decimal
from pathlib import Path

import pytest
from flow_helpers import make_plan

from autobot_flow import Workflow
from autobot_flow.adapters.base import Message, ModelError
from autobot_flow.adapters.frameworks.langchain_model import LangChainModel, Price
from autobot_flow.spec.config import WorkflowConfig

Q = [Message("user", "q")]


async def test_usage_metadata_maps_to_tokens(fake_langchain) -> None:
    reply = fake_langchain.FakeReply(
        "x", usage_metadata={"input_tokens": 3, "output_tokens": 4, "total_tokens": 7}
    )
    done = await LangChainModel(fake_langchain.FakeChat([reply])).complete(Q)
    assert (done.input_tokens, done.output_tokens, done.cost_usd) == (3, 4, None)


async def test_response_metadata_is_the_fallback(fake_langchain) -> None:
    reply = fake_langchain.FakeReply(
        "x", response_metadata={"token_usage": {"prompt_tokens": 5, "completion_tokens": 6}}
    )
    done = await LangChainModel(fake_langchain.FakeChat([reply])).complete(Q)
    assert (done.input_tokens, done.output_tokens) == (5, 6)


@pytest.mark.parametrize(
    "usage",
    [
        None,
        {},
        {"input_tokens": 3},
        {"input_tokens": True, "output_tokens": 4},
        {"input_tokens": "3", "output_tokens": 4},
        {"input_tokens": -1, "output_tokens": 4},
    ],
)
async def test_unusable_usage_is_none_not_a_guess(fake_langchain, usage) -> None:
    reply = fake_langchain.FakeReply("x", usage_metadata=usage)
    done = await LangChainModel(fake_langchain.FakeChat([reply])).complete(Q)
    assert (done.input_tokens, done.output_tokens) == (None, None)


async def test_cost_comes_only_from_a_user_price(fake_langchain) -> None:
    reply = fake_langchain.FakeReply("x", usage_metadata={"input_tokens": 3, "output_tokens": 4})
    price = Price(Decimal("1000"), Decimal("2000"))
    done = await LangChainModel(fake_langchain.FakeChat([reply]), price=price).complete(Q)
    assert done.cost_usd == Decimal("0.011")


async def test_a_price_without_token_counts_gives_no_cost(fake_langchain) -> None:
    chat = fake_langchain.FakeChat([fake_langchain.FakeReply("x")])
    done = await LangChainModel(chat, price=Price(Decimal(1), Decimal(1))).complete(Q)
    assert done.cost_usd is None


def test_price_must_be_a_non_negative_decimal() -> None:
    with pytest.raises(ValueError):
        Price(Decimal(-1), Decimal(1))
    with pytest.raises(ValueError):
        Price(1.5, Decimal(1))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Price(Decimal("NaN"), Decimal(1))


async def test_timeout_is_a_retryable_error(fake_langchain) -> None:
    chat = fake_langchain.FakeChat([fake_langchain.FakeReply("x")], delay=1.0)
    with pytest.raises(ModelError) as caught:
        await LangChainModel(chat).complete(Q, timeout=0.01)
    assert caught.value.retryable is True


class HttpError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__("boom")
        self.status_code = status


@pytest.mark.parametrize(
    ("status", "retryable"),
    [(408, True), (409, True), (429, True), (500, True), (503, True), (400, False), (401, False)],
)
async def test_http_status_decides_retryable(fake_langchain, status, retryable) -> None:
    chat = fake_langchain.FakeChat([HttpError(status)])
    with pytest.raises(ModelError) as caught:
        await LangChainModel(chat).complete(Q)
    assert caught.value.retryable is retryable
    assert "HttpError" in str(caught.value)


async def test_an_error_without_a_status_is_not_retryable(fake_langchain) -> None:
    with pytest.raises(ModelError) as caught:
        await LangChainModel(fake_langchain.FakeChat([ValueError("x")])).complete(Q)
    assert caught.value.retryable is False


async def test_response_status_is_also_read(fake_langchain) -> None:
    error = Exception("x")
    error.response = types.SimpleNamespace(status_code=429)  # type: ignore[attr-defined]
    with pytest.raises(ModelError) as caught:
        await LangChainModel(fake_langchain.FakeChat([error])).complete(Q)
    assert caught.value.retryable is True


async def test_long_messages_are_cut_and_cancellation_passes_through(fake_langchain) -> None:
    with pytest.raises(ModelError) as caught:
        await LangChainModel(fake_langchain.FakeChat([Exception("k" * 5000)])).complete(Q)
    assert len(str(caught.value)) < 300
    with pytest.raises(asyncio.CancelledError):
        await LangChainModel(fake_langchain.FakeChat([asyncio.CancelledError()])).complete(Q)


# --- through a real Workflow: budgets must fail closed when usage is not reported -------------

_FINAL = '{"type":"final","output":"done"}'


def _workflow(tmp_path: Path, fake_langchain, reply, budget=None, price=None):
    settings = WorkflowConfig.model_validate({"goal": "Test", "budget": budget or {}})
    chat = fake_langchain.FakeChat([reply])
    workflow = Workflow(
        settings, root=tmp_path, models={"default": LangChainModel(chat, price=price)}
    )
    return workflow, make_plan(settings, [])


def test_tokens_are_counted_when_reported(tmp_path: Path, fake_langchain) -> None:
    reply = fake_langchain.FakeReply(_FINAL, usage_metadata={"input_tokens": 3, "output_tokens": 4})
    workflow, plan = _workflow(tmp_path, fake_langchain, reply)
    result = workflow.run(plan=plan)
    assert result.status == "completed"
    assert result.usage["tokens"] == 7


def test_a_token_budget_fails_closed_without_usage(tmp_path: Path, fake_langchain) -> None:
    workflow, plan = _workflow(
        tmp_path, fake_langchain, fake_langchain.FakeReply(_FINAL), budget={"tokens": 100}
    )
    result = workflow.run(plan=plan)
    assert result.status == "failed"
    assert "doesn't report tokens" in result.errors["one"]


def test_a_usd_budget_fails_closed_without_a_price(tmp_path: Path, fake_langchain) -> None:
    reply = fake_langchain.FakeReply(_FINAL, usage_metadata={"input_tokens": 3, "output_tokens": 4})
    workflow, plan = _workflow(tmp_path, fake_langchain, reply, budget={"usd": "1"})
    result = workflow.run(plan=plan)
    assert result.status == "failed"
    assert "doesn't report cost" in result.errors["one"]


def test_cost_is_counted_with_a_price(tmp_path: Path, fake_langchain) -> None:
    reply = fake_langchain.FakeReply(_FINAL, usage_metadata={"input_tokens": 3, "output_tokens": 4})
    price = Price(Decimal("1000"), Decimal("2000"))
    workflow, plan = _workflow(tmp_path, fake_langchain, reply, budget={"usd": "1"}, price=price)
    result = workflow.run(plan=plan)
    assert result.status == "completed"
    assert Decimal(str(result.usage["usd"])) == Decimal("0.011")
