"""What a model gateway tells about one response, and what it is asked for in return.

Headers are read here and never copied into chat traces.
"""

import re
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar, Final

import httpx2
import openai
from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_openai import ChatOpenAI
from langchain_openai.chat_models.base import OpenAIContextOverflowError
from pydantic import Field, PrivateAttr

from app.agent_runtime.claude_cache_marks import ClaudeCacheMarks
from app.agent_runtime.lease_provider_retry_policy import SendAgain
from app.agent_runtime.openrouter_session import OpenRouterSession
from app.agent_runtime.tool_choice import OptionalToolChoice
from app.marketplace.secret_scan import SECRET_CONTENT_PATTERNS

_FALLBACKS: Final = re.compile(r"[1-9][0-9]{0,2}")
_MODEL_NAME: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,99}")
_ADDRESS: Final = re.compile(
    r"://|(?:^|[/@])(?:(?:[\w-]+\.)+[A-Za-z]{2,}|\d+(?:\.\d+){3}|[\w-]+(?=:\d{2,5}(?:/|$)))"
    r"(?::\d+)?(?:/|$)"
)
_ACCOUNT: Final = re.compile(r"(?:^|/)arn:|::|\d{9}|\d{4}-\d{4}-\d{4}", re.IGNORECASE)
_RANDOM_KEY: Final = re.compile(r"[A-Za-z0-9]{20}|AIza[\w-]{35}")


@dataclass
class GatewayReceipt:
    """``answered_by`` is the model that replaced the one asked for, if its name can be kept."""

    cost: Decimal | None = None
    fell_back: bool = False
    answered_by: str | None = None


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
    if _FALLBACKS.fullmatch(response.headers.get("x-litellm-attempted-fallbacks", "")):
        receipt.fell_back = True
        receipt.answered_by = _model_name(response)


def _model_name(response: httpx2.Response) -> str | None:
    """The header is the gateway's own text, so a name that could hide an address, an account or a
    key is not kept."""
    name = response.headers.get("x-litellm-model-group", "")
    key = response.request.headers.get("authorization", "").rpartition(" ")[2]
    if (
        not _MODEL_NAME.fullmatch(name)
        or _ADDRESS.search(name)
        or _ACCOUNT.search(name)
        or _RANDOM_KEY.search(name)
        or any(pattern.search(name.encode()) for pattern in SECRET_CONTENT_PATTERNS)
        or (key and key in name)
    ):
        return None
    return name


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


def keep_gateway_cost(message: object, value: object) -> None:
    """LangChain's stream drops a key of ours from the usage but not from the response metadata."""
    usage = getattr(message, "usage_metadata", None)
    cost = _price(value)
    if isinstance(message, AIMessage) and isinstance(usage, dict) and cost is not None:
        amount = {"moldy_cost_usd_e8": int(cost * 100_000_000)}
        usage.update(amount)
        message.response_metadata = {**message.response_metadata, **amount}


def _preserve_cost(message: object, raw: object) -> None:
    if isinstance(raw, dict):
        keep_gateway_cost(message, raw.get("cost"))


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


def _regenerating() -> bool:
    from app.chat_recovery.fence import current_run_fence

    fence = current_run_fence()
    return fence is not None and fence.fork_source == "regenerate"


class GatewayChatOpenAI(OptionalToolChoice, ClaudeCacheMarks, OpenRouterSession, ChatOpenAI):
    """A gateway may answer the same request with a stored answer; a regenerated one must not."""

    stores_answers: bool = Field(default=False, exclude=True, repr=False)
    _resends: ClassVar[bool] = True
    """Whether a request that was refused with the field goes once more from here. A model with a
    guard leaves it to the guard, which asks for permission before every send."""
    _takes_no_field: bool = PrivateAttr(default=False)
    _refused: list[list[BaseMessage]] = PrivateAttr(default_factory=list)

    def _get_request_payload(
        self,
        input_: LanguageModelInput,
        *,
        stop: list[str] | None = None,
        asks_fresh: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        if asks_fresh:
            extra_body = payload.get("extra_body") or {}
            payload["extra_body"] = {**extra_body, "cache": {"no-cache": True}}
        return payload

    def _asks_fresh(self, messages: list[BaseMessage]) -> bool:
        if not self.stores_answers or self._takes_no_field or not _regenerating():
            return False
        return messages not in self._refused

    @contextmanager
    def _with_the_field(self, messages: list[BaseMessage]) -> Iterator[None]:
        """Let a refused request go once more without the field, which a server may not know.

        Only the answer to the request itself has these errors; a broken stream has another one.
        """
        try:
            yield
        except (openai.BadRequestError, openai.UnprocessableEntityError) as error:
            self._refused.append(messages)
            if not self._resends:
                raise SendAgain from error

    @contextmanager
    def _without_the_field(self, messages: list[BaseMessage]) -> Iterator[None]:
        """How a refused request ends without the field tells whether the field was the reason.

        A busy server tells nothing, so a retry of that request goes without the field too.
        """
        again = messages in self._refused
        try:
            yield
        except (openai.BadRequestError, openai.UnprocessableEntityError):
            if again and messages in self._refused:
                self._refused.remove(messages)
            raise
        if again:
            self._takes_no_field = True

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        with _overflow_by_code():
            if self._asks_fresh(messages):
                with self._with_the_field(messages):
                    return super()._generate(messages, *args, asks_fresh=True, **kwargs)
            with self._without_the_field(messages):
                return super()._generate(messages, *args, **kwargs)

    async def _agenerate(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> ChatResult:
        with _overflow_by_code():
            if self._asks_fresh(messages):
                with self._with_the_field(messages):
                    return await super()._agenerate(messages, *args, asks_fresh=True, **kwargs)
            with self._without_the_field(messages):
                return await super()._agenerate(messages, *args, **kwargs)

    def _stream(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> Iterator[ChatGenerationChunk]:
        with _overflow_by_code():
            if self._asks_fresh(messages):
                with self._with_the_field(messages):
                    yield from super()._stream(messages, *args, asks_fresh=True, **kwargs)
                    return
            with self._without_the_field(messages):
                yield from super()._stream(messages, *args, **kwargs)

    async def _astream(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> AsyncIterator[ChatGenerationChunk]:
        with _overflow_by_code():
            if self._asks_fresh(messages):
                with self._with_the_field(messages):
                    async for chunk in super()._astream(messages, *args, asks_fresh=True, **kwargs):
                        yield chunk
                    return
            with self._without_the_field(messages):
                async for chunk in super()._astream(messages, *args, **kwargs):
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
