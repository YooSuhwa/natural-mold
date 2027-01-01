"""Run every send of a model object under the gateway's rules.

A model object asks its guard for each send (``LeaseBoundChatModelMixin``), so tools, structured
output and prompt-cache marks stay the work of the provider's own class.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from decimal import Decimal
from time import monotonic
from typing import Any, NamedTuple, cast
from uuid import UUID

from langchain_core.exceptions import ModelRefusalError
from langchain_core.messages import AIMessage
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.errors import NodeCancelledError

from app.agent_runtime.gateway_cost import (
    GatewayReceipt,
    capture_gateway_cost,
    keep_gateway_cost,
)
from app.agent_runtime.lease_bound_model import LeaseSendGuard, _aclose
from app.agent_runtime.lease_provider_retry_policy import SendAgain
from app.agent_runtime.runtime.model_refusal import refusal_in_message, resending_refused_request
from app.agent_runtime.stream_retry_authority import current_model_attempt
from app.agent_runtime.stream_retry_policy import (
    PartialModelStreamError,
    record_stream_attempt,
    stop_delegation_retry,
)

from .attempts import Limits, wait_before_retry
from .contracts import (
    CallSpec,
    Failure,
    Ledger,
    LLMErrorKind,
    LogicalCall,
    ModelInput,
    NullLedger,
    Outcome,
    Route,
    RouteCall,
    Ticket,
    Usage,
)
from .errors import AgentGatewayUnavailable, classify, oversized_body, provider_budget_exceeded
from .health import RouteHealth, Selection
from .stream_frames import StreamEndpoint, StreamRetry
from .tracing import CallSpans

logger = logging.getLogger(__name__)
LOGICAL_CALL: ContextVar[LogicalCall | None] = ContextVar("llm_logical_call", default=None)
RESERVED_OUTPUT_TOKENS = 8192
_END = object()
_SEARCH_SETTLEMENTS: set[asyncio.Task[None]] = set()


async def drain_search_settlements() -> None:
    """Wait for accepted search charges when this event loop is shutting down."""
    loop = asyncio.get_running_loop()
    pending = [task for task in _SEARCH_SETTLEMENTS if task.get_loop() is loop]
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


class SendPass(NamedTuple):
    """What one send carries to agentgateway: its token, and its span when it is traced."""

    token: str
    traceparent: str | None


SEND_PASS: ContextVar[SendPass | None] = ContextVar("llm_send_pass", default=None)
type IssueToken = Callable[[RouteCall, Ticket], Awaitable[str]]


def usage_of(message: Any) -> Usage | None:
    """Counts outside the accepted range read as unreported, so a refund cannot be posted."""
    found = getattr(message, "usage_metadata", None)
    if not found:
        return None
    details = found.get("input_token_details") or {}
    cost = found.get("moldy_cost_usd_e8")
    counts = (
        found.get("input_tokens", 0),
        found.get("output_tokens", 0),
        details.get("cache_read") or 0,
        details.get("cache_creation") or 0,
        details.get("ephemeral_5m_input_tokens") or 0,
        details.get("ephemeral_1h_input_tokens") or 0,
    )
    if not all(type(count) is int and 0 <= count < 2**31 for count in counts):
        return None
    tokens_in, tokens_out, cache_read, created, five_minutes, one_hour = counts
    return Usage(
        tokens_in,
        tokens_out,
        cache_read,
        created or five_minutes + one_hour,
        None if cost is None else Decimal(cost) / 10**8,
        (getattr(message, "response_metadata", None) or {}).get("model_name"),
        one_hour,
    )


def _answered_by(usage: Usage | None, receipt: GatewayReceipt) -> Usage | None:
    """Record the model that a gateway put in place of the one that was asked."""
    if usage is None or receipt.answered_by is None:
        return usage
    return replace(usage, response_model=receipt.answered_by)


def _note_fallback(receipt: GatewayReceipt, ticket: Ticket) -> None:
    if receipt.fell_back:
        logger.warning(
            "A gateway answered with another model attempt_id=%s model=%s",
            ticket.attempt_id,
            receipt.answered_by or "unreadable",
        )


def _result_usage(result: Any) -> Usage | None:
    return usage_of(result.generations[0].message) if result.generations else None


def _reported_refusal(answer: object) -> AIMessage | None:
    """Read the provider's verdict before LangChain merges metadata into the reply."""
    metadata: dict[str, Any] = {}
    if isinstance(answer, ChatResult) and answer.generations:
        metadata = answer.llm_output or {}
        answer = answer.generations[0]
    if not isinstance(answer, ChatGeneration) or not isinstance(answer.message, AIMessage):
        return None
    message = answer.message
    if metadata or answer.generation_info:
        merged = metadata | (answer.generation_info or {}) | message.response_metadata
        message = message.model_copy(update={"response_metadata": merged})
    return message if refusal_in_message(message) is not None else None


def _refusal(started: float, first_token: int | None = None) -> Outcome:
    return Outcome(
        "failed",
        failure=Failure(LLMErrorKind.REFUSAL),
        first_token_ms=first_token,
        latency_ms=round((monotonic() - started) * 1000),
    )


def _has_output(chunk: Any) -> bool:
    """The opening frame of a stream carries no answer, so a break after it may be resent."""
    message = getattr(chunk, "message", None)
    return bool(getattr(message, "content", None) or getattr(message, "tool_call_chunks", None))


async def _within[T](seconds: float | None, attempt: Callable[[], Awaitable[T]]) -> T:
    """End a send that takes too long. The timeout must not name the cancellation it caused."""
    deadline = asyncio.timeout(seconds)
    try:
        async with deadline:
            return await attempt()
    except TimeoutError:
        if not deadline.expired():
            raise
    raise TimeoutError("The model did not answer in time")


@asynccontextmanager
async def _open_door(*_: Any, **__: Any) -> AsyncIterator[None]:
    yield None


@dataclass(frozen=True, slots=True)
class GatewayGuard(LeaseSendGuard):
    """``permit_opener`` still asks for a run's permission before every single send."""

    spec: CallSpec = cast(CallSpec, None)
    route: Route = cast(Route, None)
    ledger: Ledger = field(default_factory=NullLedger)
    limits: Limits = Limits()
    issue_token: IssueToken | None = None
    current_run: Callable[[], UUID | None] | None = None
    health: RouteHealth | None = None
    preselected: Selection | None = None
    seconds: float | None = None

    @classmethod
    def of(cls, spec: CallSpec, route: Route, ledger: Ledger, **options: Any) -> GatewayGuard:
        options.setdefault("permit_opener", _open_door)
        none = cast(Any, None)
        return cls(
            none, "llm", frozenset({"llm"}), none, spec=spec, route=route, ledger=ledger, **options
        )

    async def _begin(self, call: ModelInput | None) -> RouteCall:
        options = call.options if call else {}
        tokens = (
            count_tokens_approximately(
                call.messages, tools=options.get("tools"), chars_per_token=2, tokens_per_image=1600
            )
            if call
            else 0
        )
        asked = options.get("max_tokens") or self.spec.max_output_tokens
        most = min(self.route.max_output_tokens or RESERVED_OUTPUT_TOKENS, RESERVED_OUTPUT_TOKENS)
        from .receipts import current_event

        spec = self.spec
        if spec.purpose in {"chat", "trigger", "api"} and resending_refused_request.get():
            spec = replace(spec, purpose="chat_refusal_retry")
        if self.current_run is not None and spec.run_id is None:
            spec = replace(spec, run_id=self.current_run())
        logical = LOGICAL_CALL.get() if spec.purpose != "middleware" else None
        logical = logical or LogicalCall()
        return RouteCall(
            logical,
            spec,
            self.route,
            tokens,
            asked or most,
            current_event(call.run_id) if call else None,
            health_selection=self.preselected
            or (await self.health.for_send(self.route) if self.health else None),
            spans=CallSpans(spec, self.route, logical, call.run_id if call else None),
        )

    async def _open(self, call: RouteCall) -> tuple[Ticket, SendPass | None]:
        call.sends += 1
        call.logical.sends += 1
        ticket = await self.ledger.open(call)
        number = call.spans.sending(ticket) if call.spans else None
        if self.issue_token is None:
            return ticket, None
        return ticket, SendPass(await self.issue_token(call, ticket), number)

    @asynccontextmanager
    async def _admitted(
        self, call: RouteCall, wait: float | None, endpoint: StreamEndpoint | None = None
    ) -> AsyncIterator[tuple[Ticket, SendPass | None]]:
        """Wait, ask for permission again and record the send that follows."""
        permit = self._permit()
        retry = call.logical.stream_retry
        previous_sends = call.logical.sends
        entered = False
        try:
            if wait is not None:
                await self.sleep(wait)
            await permit.__aenter__()
            entered = True
            if call.route.registration_id:
                from .registry import require_current

                await require_current(call.spec, call.route)
            elif call.route.credential_id and call.route.transport == "direct":
                from .registry import require_current_key

                await require_current_key(call.spec, call.route)
            if retry is not None:
                retry.verify(endpoint)
            admitted = await self._open(call)
            if retry is not None:
                retry.verify(endpoint)
                call.logical.stream_retry = None
        except BaseException as error:
            call.logical.stopped = True
            if entered:
                await permit.__aexit__(None, None, None)
            failure = classify(error)
            state = "cancelled" if failure.kind is LLMErrorKind.CANCELLED else "failed"
            if retry is not None:
                record_stream_attempt(
                    attempt=previous_sends,
                    output_started=False,
                    outcome="cancelled" if state == "cancelled" else "denied",
                )
            await self._settled(
                self.ledger.abandon(call, failure), call, Outcome(state, failure=failure)
            )
            if isinstance(error, asyncio.CancelledError) and current_model_attempt() is not None:
                task = asyncio.current_task()
                if task is not None and not task.cancelling():
                    stop_delegation_retry(error)
                    raise NodeCancelledError("model") from error
            raise
        try:
            yield admitted
        finally:
            await permit.__aexit__(None, None, None)

    async def _record_health(self, call: RouteCall, failure: Failure | None) -> bool:
        if self.health is None or call.health_selection is None:
            return False
        try:
            return await self.health.record(call.route, failure, probe=call.health_selection)
        except Exception:
            logger.warning("Could not record model health for %s", call.route.model_id)
            return False

    async def _close(self, call: RouteCall, ticket: Ticket, outcome: Outcome) -> None:
        if self.spec.purpose != "memory_search":
            await self._settled(self.ledger.close(call, ticket, outcome), call, outcome)
        else:
            task = asyncio.create_task(
                self._settled(self.ledger.close(call, ticket, outcome), call, outcome)
            )
            _SEARCH_SETTLEMENTS.add(task)
            task.add_done_callback(_SEARCH_SETTLEMENTS.discard)
        if outcome.state == "success" and call.health_selection and call.health_selection.once:
            await self._record_health(call, None)

    async def _settled(
        self, work: Coroutine[Any, Any, Decimal | None], call: RouteCall, outcome: Outcome
    ) -> None:
        booked = asyncio.ensure_future(work)
        try:
            await self._shielded(booked, call)
        finally:
            if call.spans is not None:
                call.spans.sent(outcome)
                if outcome.final:
                    done = booked.done() and not booked.cancelled() and not booked.exception()
                    call.spans.finish(outcome, booked.result() if done else None)

    @staticmethod
    async def _shielded(task: asyncio.Future[Decimal | None], call: RouteCall) -> None:
        """A cancelled caller must not cancel the record of what it already spent."""
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.wait([task])
            raise
        except Exception:
            logger.warning("llm effect %s was not closed", call.effect_id, exc_info=True)

    async def _fail(
        self, call: RouteCall, ticket: Ticket, error: BaseException, started: float
    ) -> float | None:
        retry = call.logical.stream_retry
        failure = retry.failure if retry is not None and retry.error is error else classify(error)
        gateway_unreachable = (
            call.route.transport == "agentgateway"
            and failure.kind is LLMErrorKind.CONNECT
            and failure.sent == "no"
        )
        if gateway_unreachable:
            failure = Failure(LLMErrorKind.GATEWAY)
        latency = round((monotonic() - started) * 1000)
        if isinstance(error, SendAgain):
            call.uncounted += 1
            call.logical.sends -= 1
            refused = Outcome("failed", failure=failure, final=False, latency_ms=latency)
            await self._close(call, ticket, refused)
            return 0.0
        try:
            excluded = await self._record_health(call, failure)
        except asyncio.CancelledError:
            await self._close(
                call, ticket, Outcome("cancelled", failure=failure, latency_ms=latency)
            )
            raise
        once = call.health_selection and call.health_selection.once
        wait = (
            None
            if excluded or once
            else wait_before_retry(
                failure,
                route_sends=call.sends - call.uncounted,
                total_sends=call.logical.sends,
                limits=Limits(1, 1) if call.spec.purpose == "chat_refusal_retry" else self.limits,
            )
        )
        cancelled = failure.kind is LLMErrorKind.CANCELLED
        state = "cancelled" if cancelled else "failed"
        await self._close(
            call,
            ticket,
            Outcome(state, failure=failure, final=wait is None, latency_ms=latency),
        )
        if gateway_unreachable and wait is None:
            raise AgentGatewayUnavailable("Could not connect to agentgateway") from error
        if (
            failure.kind is LLMErrorKind.QUOTA
            and call.route.credential_id is not None
            and call.spec.purpose in {"chat", "chat_refusal_retry", "middleware", "trigger", "api"}
            and not provider_budget_exceeded(error)
        ):
            from app.credentials.balance_notices import BalanceNotice

            notice = BalanceNotice(
                call.spec.tenant_id, call.spec.org_id, call.route.credential_id, call.route.provider
            )
            if call.logical is LOGICAL_CALL.get():
                call.logical.balance_notice = notice
            else:
                await notice.deliver()
        if (too_large := oversized_body(error)) is not None and too_large is not error:
            raise too_large from None
        return wait

    async def send[T](
        self,
        attempt: Callable[[], Awaitable[T]],
        *,
        call: ModelInput | None = None,
        measure: Callable[[T], Usage | None] = _result_usage,
        input_tokens: int | None = None,
        run_event_id: UUID | None = None,
    ) -> T:
        record = await self._begin(call)
        if input_tokens is not None:
            record.input_tokens, record.output_tokens = (
                input_tokens,
                self.spec.max_output_tokens or 0,
            )
        if run_event_id is not None:
            record.run_event_id = run_event_id
        wait = None
        while True:
            async with self._admitted(record, wait) as (ticket, carried):
                started = monotonic()
                previous = SEND_PASS.set(carried)
                try:
                    with capture_gateway_cost() as receipt:
                        result = await _within(self.seconds, attempt)
                except (Exception, asyncio.CancelledError) as error:
                    wait = await self._fail(record, ticket, error, started)
                    if wait is None:
                        raise
                else:
                    _note_fallback(receipt, ticket)
                    if _reported_refusal(result) is not None:
                        outcome = _refusal(started)
                    else:
                        latency = round((monotonic() - started) * 1000)
                        usage = measure(result)
                        if receipt.cost is not None and (
                            usage is None or usage.provider_cost is None
                        ):
                            usage = replace(usage or Usage(), provider_cost=receipt.cost)
                            if isinstance(result, ChatResult) and result.generations:
                                keep_gateway_cost(result.generations[0].message, str(receipt.cost))
                        outcome = Outcome(
                            "success", _answered_by(usage, receipt), latency_ms=latency
                        )
                    await self._close(record, ticket, outcome)
                    return result
                finally:
                    SEND_PASS.reset(previous)

    async def stream[T](
        self,
        attempt: Callable[[], AsyncIterator[T]],
        *,
        current_base_url: Callable[[], object] | None = None,
        call: ModelInput | None = None,
    ) -> AsyncIterator[T]:
        record = await self._begin(call)
        endpoint = StreamEndpoint(self.provider, self.client_base_url, current_base_url)
        wait = None
        while True:
            waiting: list[T] = []
            merged: Any = None
            characters = 0
            first_token = None
            refused: AIMessage | None = None
            chunks = attempt()
            try:
                async with self._admitted(record, wait, endpoint) as (ticket, carried):
                    origin = endpoint.origin()
                    started = monotonic()
                    chunk, broken, receipt = await self._first(chunks, carried)
            except BaseException:
                await _aclose(chunks)
                raise
            try:
                if broken is not None:
                    raise broken
                _note_fallback(receipt, ticket)
                while chunk is not _END:
                    if refused is None:
                        refused = _reported_refusal(chunk)
                        if refused is not None:
                            record.logical.stopped = True
                    message = cast(Any, chunk).message
                    characters += len(str(message.content or message.tool_call_chunks or ""))
                    if message.usage_metadata:
                        merged = message if merged is None else merged + message
                    if first_token is None and not _has_output(chunk):
                        waiting.append(cast(T, chunk))
                    else:
                        if first_token is None:
                            record.logical.stopped = True
                            first_token = round((monotonic() - started) * 1000)
                            for held in waiting:
                                yield held
                        yield cast(T, chunk)
                    chunk = await anext(chunks, _END)
                for held in waiting if first_token is None else ():
                    yield held
            except SendAgain as error:
                wait = await self._fail(record, ticket, error, started)
            except (Exception, asyncio.CancelledError, GeneratorExit) as error:
                failure = classify(error)
                if refused is not None or failure.kind is LLMErrorKind.REFUSAL:
                    outcome = _refusal(started, first_token)
                    await self._close(record, ticket, outcome)
                    await self._record_health(record, outcome.failure)
                    if failure.kind in (LLMErrorKind.CANCELLED, LLMErrorKind.REFUSAL):
                        raise
                    raise ModelRefusalError(raw_message=refused) from None
                if first_token is None:
                    record.logical.stream_retry = StreamRetry.recognize(endpoint, origin, error)
                    wait = await self._fail(record, ticket, error, started)
                    if wait is None:
                        raise
                else:
                    outcome = self._cut(record, error, merged, characters, first_token, started)
                    outcome = replace(outcome, usage=_answered_by(outcome.usage, receipt))
                    await self._close(record, ticket, outcome)
                    await self._record_health(record, failure)
                    if failure.kind is LLMErrorKind.CANCELLED:
                        raise
                    raise PartialModelStreamError() from error
            else:
                if refused is not None:
                    outcome = _refusal(started, first_token)
                else:
                    outcome = Outcome(
                        "success",
                        _answered_by(usage_of(merged), receipt),
                        first_token_ms=first_token,
                        latency_ms=round((monotonic() - started) * 1000),
                    )
                await self._close(record, ticket, outcome)
                return
            finally:
                await _aclose(chunks)

    @staticmethod
    async def _first(
        chunks: AsyncIterator[Any], carried: SendPass | None
    ) -> tuple[Any, BaseException | None, GatewayReceipt]:
        """The request leaves with the first read, so the permission and the token cover it.

        A stream's headers leave before its cost is known, so only the model is read from them.
        """
        previous = SEND_PASS.set(carried)
        with capture_gateway_cost() as receipt:
            try:
                return await anext(chunks, _END), None, receipt
            except (Exception, asyncio.CancelledError) as error:
                return _END, error, receipt
            finally:
                SEND_PASS.reset(previous)

    @staticmethod
    def _cut(
        record: RouteCall,
        error: BaseException,
        merged: Any,
        characters: int,
        first_token: int,
        started: float,
    ) -> Outcome:
        failure = classify(error)
        cancelled = failure.kind is LLMErrorKind.CANCELLED
        known = usage_of(merged)
        written = -(-characters // 2)
        usage = Usage(
            known.tokens_in if known and known.tokens_in else record.input_tokens,
            max(known.tokens_out if known else 0, written),
            known.cache_read if known else 0,
            known.cache_write if known else 0,
            provider_cost=known.provider_cost if known else None,
            cache_write_hour=known.cache_write_hour if known else 0,
        )
        return Outcome(
            "cancelled" if cancelled else "failed",
            usage,
            failure if cancelled else classify(PartialModelStreamError()),
            estimated=True,
            first_token_ms=first_token,
            latency_ms=round((monotonic() - started) * 1000),
        )


__all__ = [
    "LOGICAL_CALL",
    "SEND_PASS",
    "GatewayGuard",
    "drain_search_settlements",
    "usage_of",
]
