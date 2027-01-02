"""What a caller hands over and what each send reports back."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal, Protocol
from uuid import UUID, uuid4

from app.execution_digest import digest

Sent = Literal["no", "maybe"]
ONE_HOUR_WRITE = 2
"""How many plain input tokens a token costs that stays in the cache for an hour."""

if TYPE_CHECKING:
    from app.credentials.balance_notices import BalanceNotice

    from .health import Selection
    from .stream_frames import StreamRetry
    from .tracing import CallSpans


class LLMErrorKind(StrEnum):
    CONNECT = "connect"
    SERVER = "server"
    TIMEOUT = "timeout"
    RATE_LIMIT = "rate_limit"
    QUOTA = "quota"
    AUTH = "auth"
    MODEL_GONE = "model_gone"
    CONTEXT = "context"
    BAD_REQUEST = "bad_request"
    REFUSAL = "refusal"
    PARTIAL = "partial"
    BUDGET = "budget"
    DENIED = "denied"
    GATEWAY = "gateway"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class Failure:
    """``sent`` is ``maybe`` when the provider may have worked on, and charged, the request."""

    kind: LLMErrorKind
    sent: Sent = "no"
    status: int | None = None
    retry_after: float | None = None
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class CallSpec:
    """Who asked for the answer, and what for. A call without a person is billed to the company."""

    purpose: str
    tenant_id: UUID
    org_id: UUID | None = None
    user_id: UUID | None = None
    agent_id: UUID | None = None
    run_id: UUID | None = None
    team_reservation_id: UUID | None = None
    max_output_tokens: int | None = None
    origin_run_id: UUID | None = None

    @property
    def source_kind(self) -> str:
        if self.user_id is None or self.org_id is None:
            return self.purpose if self.purpose in SYSTEM_PURPOSES else "llm_system"
        return "llm_run" if self.run_id else "llm_call"


SYSTEM_PURPOSES = frozenset({"memory_index", "health_check", "llm_system"})


@dataclass(frozen=True, slots=True)
class Route:
    """One connection. With agentgateway, credential_id identifies the key and api_key is empty."""

    provider: str
    model_name: str
    api_key: str = field(repr=False)
    base_url: str | None = None
    model_id: UUID | None = None
    input_price: Decimal | None = None
    output_price: Decimal | None = None
    cache_read_price: Decimal | None = None
    cache_write_price: Decimal | None = None
    max_output_tokens: int | None = None
    transport: Literal["direct", "agentgateway"] = "direct"
    credential_id: UUID | None = None
    registration_id: UUID | None = None
    registration_version: int | None = None
    credential_version: str | None = None

    @property
    def key(self) -> str:
        key = str(self.credential_id) if self.credential_id else digest(self.api_key)
        return digest([self.provider, self.model_name, self.base_url, key])

    @property
    def rate_version(self) -> str:
        prices = (
            self.input_price,
            self.output_price,
            self.cache_read_price,
            self.cache_write_price,
        )
        return digest([self.provider, self.model_name, *map(str, prices)])


@dataclass(frozen=True, slots=True)
class Usage:
    tokens_in: int = 0
    tokens_out: int = 0
    cache_read: int = 0
    cache_write: int = 0
    provider_cost: Decimal | None = None
    response_model: str | None = None
    cache_write_hour: int = 0
    """The part of ``cache_write`` that stays for an hour."""


@dataclass(slots=True)
class LogicalCall:
    """One question of the caller. Its sends share one budget, also across routes."""

    call_id: UUID = field(default_factory=uuid4)
    sends: int = 0
    opened: bool = False
    stopped: bool = False
    stream_retry: StreamRetry | None = field(default=None, repr=False)
    balance_notice: BalanceNotice | None = field(default=None, repr=False)


@dataclass(slots=True)
class Ticket:
    """The record of one send, written before the send."""

    attempt_id: UUID
    input_estimate: Decimal


@dataclass(slots=True)
class RouteCall:
    """The sends of one logical call on one route: one effect and one reservation."""

    logical: LogicalCall
    spec: CallSpec
    route: Route
    input_tokens: int
    output_tokens: int
    run_event_id: UUID | None = None
    effect_id: UUID | None = None
    reservation_id: UUID | None = None
    sends: int = 0
    uncounted: int = 0
    """The sends that an optional field cost. They use up no retry."""
    spans: CallSpans | None = None
    health_selection: Selection | None = None


@dataclass(frozen=True, slots=True)
class Outcome:
    state: Literal["success", "failed", "cancelled"]
    usage: Usage | None = None
    failure: Failure | None = None
    final: bool = True
    estimated: bool = False
    first_token_ms: int | None = None
    latency_ms: int | None = None


@dataclass(frozen=True, slots=True)
class ReservedSend:
    """A send its owner already approved, paid for and claimed. The gateway only makes it once."""

    job_id: UUID
    slot: str
    quote_id: str
    attempt_id: UUID


class Ledger(Protocol):
    async def open(self, call: RouteCall) -> Ticket: ...

    async def close(self, call: RouteCall, ticket: Ticket, outcome: Outcome) -> Decimal | None:
        """The amount booked for the whole effect, once a final outcome settles it."""
        ...

    async def abandon(self, call: RouteCall, failure: Failure) -> Decimal | None:
        """No further send follows on this route: settle what its sends may have cost."""
        ...


class NullLedger:
    async def open(self, call: RouteCall) -> Ticket:
        return Ticket(uuid4(), Decimal(0))

    async def close(self, call: RouteCall, ticket: Ticket, outcome: Outcome) -> Decimal | None:
        return None

    async def abandon(self, call: RouteCall, failure: Failure) -> Decimal | None:
        return None


class BudgetExceeded(Exception):
    code = "quota_exceeded"


@dataclass(frozen=True, slots=True)
class ModelInput:
    messages: Any
    options: dict[str, Any]
    run_id: UUID | None = None
