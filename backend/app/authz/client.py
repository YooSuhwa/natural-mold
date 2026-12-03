"""Bounded native SDK adapter; unavailable authorization never becomes an allow."""

import logging
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, Literal, TypeVar

import anyio
from aiohttp import ClientError
from openfga_sdk.client import (
    ClientCheckRequest,
    ClientConfiguration,
    OpenFgaClient,
)
from openfga_sdk.client.models import (
    ClientTuple,
    ClientWriteRequest,
    ClientWriteRequestOnDuplicateWrites,
    ClientWriteRequestOnMissingDeletes,
    ConflictOptions,
)
from openfga_sdk.client.models.batch_check_item import ClientBatchCheckItem
from openfga_sdk.client.models.batch_check_request import ClientBatchCheckRequest
from openfga_sdk.client.models.list_objects_request import ClientListObjectsRequest
from openfga_sdk.configuration import RetryParams
from openfga_sdk.credentials import CredentialConfiguration, Credentials
from openfga_sdk.exceptions import ApiException, FgaValidationException
from openfga_sdk.models.object_relation import ObjectRelation
from openfga_sdk.models.read_request_tuple_key import ReadRequestTupleKey
from openfga_sdk.models.relationship_condition import RelationshipCondition
from openfga_sdk.models.userset import Userset
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    TypeAdapter,
    ValidationError,
)

from app.authz.config import AuthzSettings
from app.authz.tuple_types import RelationTuple

logger = logging.getLogger(__name__)
T = TypeVar("T")
_ALLOWED = TypeAdapter(StrictBool)
Consistency = Literal["MINIMIZE_LATENCY", "HIGHER_CONSISTENCY"]


class CheckQuery(BaseModel):
    model_config = ConfigDict(frozen=True)
    user: str
    relation: str
    object: str
    context: dict[str, int | str] = Field(default_factory=dict)


class ListQuery(BaseModel):
    model_config = ConfigDict(frozen=True)
    user: str
    relation: str
    type: str
    context: dict[str, int | str] = Field(default_factory=dict)


class AuthzUnavailable(RuntimeError):
    """An operation could not produce a trustworthy authorization answer."""

    def __init__(self, operation: str) -> None:
        self.operation = operation
        super().__init__(f"OpenFGA {operation} unavailable")


@dataclass(slots=True)
class ClientMetrics:
    """Mutable low-cardinality counters; no principal/resource/token labels."""

    counts: Counter[tuple[str, str]] = field(default_factory=Counter)
    seconds: dict[str, float] = field(default_factory=dict)

    def record(self, operation: str, outcome: str, seconds: float) -> None:
        self.counts[(operation, outcome)] += 1
        self.seconds[operation] = self.seconds.get(operation, 0) + seconds


def sdk_configuration(settings: AuthzSettings) -> ClientConfiguration:
    """SDK owns transient retry; outer operation budget includes those retries."""
    return ClientConfiguration(
        api_url=settings.openfga_api_url,
        store_id=settings.openfga_store_id or None,
        authorization_model_id=settings.openfga_model_id or None,
        credentials=Credentials(
            method="api_token",
            configuration=CredentialConfiguration(
                api_token=settings.openfga_api_token.get_secret_value()
            ),
        ),
        timeout_millisec=settings.openfga_timeout_ms,
        retry_params=RetryParams(max_retry=2, min_wait_in_ms=25),
        ssl_ca_cert=settings.openfga_ca_cert or None,
    )


class FgaClient:
    """Typed adapter over an owned SDK session; no request-to-request result cache."""

    def __init__(self, sdk: OpenFgaClient, timeout_ms: int) -> None:
        self.sdk = sdk
        self.timeout_seconds = timeout_ms / 1000
        self.metrics = ClientMetrics()
        self._room_batch_pin: tuple[str, str] | None = None
        self._room_view_relations: frozenset[str] = frozenset()

    async def prepare_room_batch(self) -> None:
        """Read relation definitions once from the immutable model used by this replica."""
        self._room_batch_pin = None
        store, pin = self.sdk.get_store_id(), self.sdk.get_authorization_model_id()
        if not store or not pin:
            return
        try:
            reply = await self._run(
                "read_room_model",
                self.sdk.read_authorization_model({"authorization_model_id": pin}),
            )
        except (AuthzUnavailable, TypeError, ValueError):
            # Metadata is optional. The ordinary individual relation checks still run.
            return
        model = getattr(reply, "authorization_model", None)
        if model is None or model.id != pin or model.schema_version != "1.1":
            return
        rooms = [entry for entry in model.type_definitions or () if entry.type == "room"]
        if len(rooms) != 1 or not rooms[0].relations:
            return
        view = Userset(computed_userset=ObjectRelation(object="", relation="can_view"))
        aliases = {r for r in ("can_post", "can_request") if rooms[0].relations.get(r) == view}
        if aliases:
            self._room_view_relations = frozenset({"can_view", *aliases})
            self._room_batch_pin = store, pin

    async def _run(self, operation: str, call: Awaitable[T]) -> T:
        started = monotonic()
        outcome = "error"
        try:
            with anyio.fail_after(self.timeout_seconds):
                result = await call
            outcome = "success"
            return result
        except (
            TimeoutError,
            ClientError,
            ApiException,
            FgaValidationException,
            ValidationError,
        ) as exc:
            # 14.3 ``authz_check_errors``: low-cardinality labels only (H-04).
            logger.warning(
                "authz_check_errors", extra={"operation": operation, "error": type(exc).__name__}
            )
            raise AuthzUnavailable(operation) from exc
        finally:
            self.metrics.record(operation, outcome, monotonic() - started)

    async def ping(self) -> None:
        """Cheapest store-scoped call; the H-04 health probe times it."""
        await self._run("ping", self.sdk.get_store())

    async def check(
        self, query: CheckQuery, *, consistency: Consistency = "MINIMIZE_LATENCY"
    ) -> bool:
        return await self._run("check", self._check(query, consistency))

    async def _check(self, query: CheckQuery, consistency: Consistency) -> bool:
        response = await self.sdk.check(
            ClientCheckRequest(
                user=query.user, relation=query.relation, object=query.object, context=query.context
            ),
            {"consistency": consistency},
        )
        return _ALLOWED.validate_python(response.allowed)

    async def batch_check(
        self, queries: Sequence[CheckQuery], *, consistency: Consistency = "MINIMIZE_LATENCY"
    ) -> tuple[bool, ...]:
        if not queries:
            return ()
        return await self._run("batch_check", self._batch_check(queries, consistency))

    async def _batch_check(
        self, queries: Sequence[CheckQuery], consistency: Consistency
    ) -> tuple[bool, ...]:
        checks = queries
        positions: list[int] | None = None
        options: dict[str, Any] = {
            "consistency": consistency,
            "max_batch_size": 50,
            "max_parallel_requests": 4,
        }
        if self._room_batch_pin is not None and self._room_batch_pin == (
            self.sdk.get_store_id(),
            self.sdk.get_authorization_model_id(),
        ):
            # A direct alias asks the identical live question. Only equal input contexts
            # in this one batch share an answer; every subsequent send checks again.
            options["authorization_model_id"] = self._room_batch_pin[1]
            checks, positions = self._distinct_room_checks(queries)
        response = await self.sdk.batch_check(
            ClientBatchCheckRequest(
                checks=[
                    ClientBatchCheckItem(
                        user=query.user,
                        relation=query.relation,
                        object=query.object,
                        context=query.context,
                        correlation_id=str(index),
                    )
                    for index, query in enumerate(checks)
                ]
            ),
            options,
        )
        answers: dict[str, bool] = {}
        for item in response.result:
            if item.error is not None or item.correlation_id in answers:
                raise AuthzUnavailable("batch_check")
            answers[item.correlation_id] = _ALLOWED.validate_python(item.allowed)
        expected = {str(index) for index in range(len(checks))}
        if answers.keys() != expected:
            raise AuthzUnavailable("batch_check")
        return tuple(
            answers[str(i)] for i in (positions if positions is not None else range(len(checks)))
        )

    def _distinct_room_checks(
        self, queries: Sequence[CheckQuery]
    ) -> tuple[list[CheckQuery], list[int]]:
        checks: list[CheckQuery] = []
        positions: list[int] = []
        visited: dict[tuple[str, str, tuple[tuple[str, int | str], ...]], int] = {}
        for query in queries:
            index = len(checks)
            if query.object.startswith("room:") and query.relation in self._room_view_relations:
                key = query.user, query.object, tuple(sorted(query.context.items()))
                index = visited.setdefault(key, index)
            if index == len(checks):
                checks.append(query)
            elif query.relation == "can_view":
                checks[index] = query
            positions.append(index)
        return checks, positions

    async def list_objects(self, query: ListQuery) -> tuple[str, ...]:
        return await self._run("list_objects", self._list_objects(query))

    async def _list_objects(self, query: ListQuery) -> tuple[str, ...]:
        response = await self.sdk.list_objects(
            ClientListObjectsRequest(
                user=query.user, relation=query.relation, type=query.type, context=query.context
            )
        )
        return TypeAdapter(tuple[str, ...]).validate_python(response.objects)

    async def read_all(self, *, page_size: int = 100) -> AsyncIterator[RelationTuple]:
        """Every stored tuple, page by page (each page bounded by the client timeout)."""
        token = ""
        while True:
            page, token = await self._run("read", self._read_page(token, page_size))
            for item in page:
                yield item
            if not token:
                return

    async def _read_page(self, token: str, size: int) -> tuple[list[RelationTuple], str]:
        options: dict[str, int | str | dict[str, int | str]] = {"page_size": size}
        if token:
            options["continuation_token"] = token
        response = await self.sdk.read(ReadRequestTupleKey(), options)
        found = [_relation_tuple(item.key) for item in response.tuples or ()]
        return found, response.continuation_token or ""

    async def write(self, tuples: Sequence[RelationTuple]) -> None:
        """Idempotent tuple write (duplicates ignored), used by the outbox (8.6)."""
        if tuples:
            await self._run("write", self._write(tuples, deletes=False))

    async def delete(self, tuples: Sequence[RelationTuple]) -> None:
        """Idempotent tuple delete (missing tuples ignored); conditions are not part of the key."""
        if tuples:
            await self._run("delete", self._write(tuples, deletes=True))

    async def _write(self, tuples: Sequence[RelationTuple], *, deletes: bool) -> None:
        keys = [_client_tuple(item, with_condition=not deletes) for item in tuples]
        body = ClientWriteRequest(None, keys) if deletes else ClientWriteRequest(keys)
        options: dict[str, Any] = {
            "conflict": ConflictOptions(
                on_duplicate_writes=ClientWriteRequestOnDuplicateWrites.IGNORE,
                on_missing_deletes=ClientWriteRequestOnMissingDeletes.IGNORE,
            )
        }
        await self.sdk.write(body, options)


def _client_tuple(item: RelationTuple, *, with_condition: bool) -> ClientTuple:
    condition = None
    if with_condition and item.condition is not None:
        condition = RelationshipCondition(name=item.condition.name, context=item.condition.context)
    return ClientTuple(item.user, item.relation, item.object, condition=condition)


def _relation_tuple(key: Any) -> RelationTuple:
    condition = key.condition
    if condition is None:
        return RelationTuple(key.user, key.relation, key.object)
    context = TypeAdapter(Mapping[str, JsonValue]).validate_python(condition.context or {})
    return RelationTuple.of(key.user, key.relation, key.object, condition.name, context)


@asynccontextmanager
async def open_client(settings: AuthzSettings) -> AsyncIterator[FgaClient]:
    """Close the SDK's HTTP pool even when permission checks are cancelled."""
    async with OpenFgaClient(sdk_configuration(settings)) as sdk:
        yield FgaClient(sdk, settings.openfga_timeout_ms)
