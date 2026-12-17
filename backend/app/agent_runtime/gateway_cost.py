"""Read the price of a single gateway response without copying headers into chat traces."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import httpx
import openai
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_openai import ChatOpenAI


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


async def observe_gateway_cost(response: httpx.Response) -> None:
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
    # LangChain keeps token counts but discards LiteLLM's usage.cost. Its chunk
    # merger adds integers, so keep the same eight decimal places as SpendEvent.
    usage = getattr(message, "usage_metadata", None)
    if isinstance(usage, dict) and isinstance(raw, dict):
        cost = _price(raw.get("cost"))
        if cost is not None:
            usage["moldy_cost_usd_e8"] = int(cost * 100_000_000)


class GatewayChatOpenAI(ChatOpenAI):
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
