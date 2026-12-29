"""Read the price of a single gateway response without copying headers into chat traces."""

from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx2
import openai
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_openai import ChatOpenAI
from langchain_openai.chat_models.base import OpenAIContextOverflowError


@dataclass
class GatewayReceipt:
    cost: Decimal | None = None


_current: ContextVar[GatewayReceipt | None] = ContextVar("gateway_receipt", default=None)


@contextmanager
def capture_gateway_cost() -> Iterator[GatewayReceipt]:
    receipt = GatewayReceipt()
    token = _current.set(receipt)
    try:
        yield receipt
    finally:
        _current.reset(token)


async def observe_gateway_cost(response: httpx2.Response) -> None:
    receipt = _current.get()
    if receipt is None or not response.is_success:
        return
    value = response.headers.get("x-litellm-response-cost")
    receipt.cost = _price(value)


def _price(value: object) -> Decimal | None:
    if type(value) not in (str, float, int) or (isinstance(value, str) and len(value) > 64):
        return None
    try:
        amount = Decimal(value) if isinstance(value, int) else Decimal(str(value))
        if amount.is_finite() and 0 <= amount < Decimal("9999.9999995"):
            return amount.quantize(Decimal("0.00000001"))
    except InvalidOperation:
        return None
    return None


def _preserve_cost(message: object, raw: object) -> None:
    usage = getattr(message, "usage_metadata", None)
    if isinstance(usage, dict) and isinstance(raw, dict):
        cost = _price(raw.get("cost"))
        if cost is not None:
            usage["moldy_cost_usd_e8"] = int(cost * 100_000_000)


@contextmanager
def _overflow_by_code() -> Iterator[None]:
    """Raise the error that makes the agent summarize and ask again.

    LangChain looks for ``context_length_exceeded`` in the text of the refusal, but the
    OpenAI SDK has kept that code out of the text since 3.0.
    """
    try:
        yield
    except OpenAIContextOverflowError:
        raise
    except openai.BadRequestError as error:
        if "context_length_exceeded" not in str(error.body):
            raise
        raise OpenAIContextOverflowError(
            message=error.message, response=error.response, body=error.body
        ) from error


class GatewayChatOpenAI(ChatOpenAI):
    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        with _overflow_by_code():
            return super()._generate(*args, **kwargs)

    async def _agenerate(self, *args: Any, **kwargs: Any) -> ChatResult:
        with _overflow_by_code():
            return await super()._agenerate(*args, **kwargs)

    def _stream(self, *args: Any, **kwargs: Any) -> Iterator[ChatGenerationChunk]:
        with _overflow_by_code():
            yield from super()._stream(*args, **kwargs)

    async def _astream(self, *args: Any, **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]:
        with _overflow_by_code():
            async for chunk in super()._astream(*args, **kwargs):
                yield chunk

    def _convert_chunk_to_generation_chunk(
        self, chunk: dict, default_chunk_class: type, base_generation_info: dict | None
    ) -> ChatGenerationChunk | None:
        generation = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info
        )
        if generation:
            _preserve_cost(generation.message, chunk.get("usage"))
        return generation

    def _create_chat_result(
        self, response: dict | openai.BaseModel, generation_info: dict | None = None
    ) -> ChatResult:
        result = super()._create_chat_result(response, generation_info)
        if len(result.generations) == 1:
            _preserve_cost(
                result.generations[0].message, (result.llm_output or {}).get("token_usage")
            )
        return result
