from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.error_codes import authorization_error
from app.config import settings
from app.database import is_postgres, platform_session
from app.exceptions import AppError
from app.execution_digest import digest
from app.models.llm_route import LlmRoute, LlmRouteHealth
from app.services.tenants.versioning import utc_timestamp

from .contracts import Failure, LLMErrorKind, Route

WINDOW = timedelta(minutes=5)
FAILURES = 5
OPEN_SECONDS = 60
MAX_OPEN_SECONDS = 600
PROBE_TTL = timedelta(seconds=30)


@dataclass(frozen=True, slots=True)
class EndpointOnly(Route):
    """An operator may see the destination without authority over its key."""


type Target = Route | LlmRoute


class Scope(NamedTuple):
    kind: str
    key: str


def scopes(route: Target) -> tuple[Scope, Scope]:
    endpoint = digest([route.provider, route.base_url, route.model_name])
    key = (
        digest(str(route.credential_id))
        if route.credential_id
        else digest([route.provider, "platform"])
    )
    return Scope("endpoint", endpoint), Scope("key", key)


def _visible_scopes(route: Target) -> tuple[Scope, ...]:
    both = scopes(route)
    return both[:1] if isinstance(route, EndpointOnly) else both


def _affected(route: Target, failure: Failure) -> Scope | None:
    endpoint, key = scopes(route)
    if failure.kind in (LLMErrorKind.CONNECT, LLMErrorKind.TIMEOUT):
        return endpoint
    if failure.kind is LLMErrorKind.SERVER and (failure.status is None or failure.status >= 500):
        return endpoint
    if failure.kind in (LLMErrorKind.AUTH, LLMErrorKind.RATE_LIMIT) or (
        failure.kind is LLMErrorKind.QUOTA and failure.status == 429
    ):
        return key
    return None


@dataclass(frozen=True, slots=True)
class RouteStatus:
    live_state: str = "closed"
    open_until: datetime | None = None
    last_error_kind: str | None = None


@dataclass(frozen=True, slots=True)
class Selection:
    index: int
    claims: tuple[tuple[Scope, datetime], ...] = ()
    forced: bool = False

    @property
    def once(self) -> bool:
        return self.forced or bool(self.claims)


ACTIVE_SELECTION: ContextVar[tuple[Route, Selection] | None] = ContextVar(
    "llm_health_selection", default=None
)


def unavailable() -> AppError:
    return AppError(
        code="llm_route_unavailable",
        message="모델에 다시 연결하고 있습니다. 잠시 후 다시 시도해 주세요.",
        status=503,
    )


type Rows = dict[Scope, LlmRouteHealth]


def _status(route: Target, rows: Rows) -> RouteStatus:
    found = [rows[k] for k in _visible_scopes(route) if k in rows]
    if not found:
        return RouteStatus()
    active = [row for row in found if row.state != "closed"]
    row = max(active or found, key=lambda item: utc_timestamp(item.open_until or item.updated_at))
    return RouteStatus(
        row.state, utc_timestamp(row.open_until) if row.open_until else None, row.last_error_kind
    )


def _token(routes: Sequence[Target], rows: Rows) -> str:
    return digest(
        [
            [
                str(route.model_id),
                str(route.id) if isinstance(route, LlmRoute) else None,
                getattr(route, "row_version", None),
                [
                    [*key, utc_timestamp(rows[key].updated_at).isoformat() if key in rows else None]
                    for key in _visible_scopes(route)
                ],
            ]
            for route in routes
        ]
    )


async def _rows(db: AsyncSession, keys: set[Scope], *, lock: bool = False) -> Rows:
    if not keys:
        return {}
    h = LlmRouteHealth
    statement = select(h).where(tuple_(h.scope_kind, h.scope_key).in_(sorted(keys)))
    if lock:
        statement = statement.order_by(h.scope_kind, h.scope_key).with_for_update()
    return {Scope(row.scope_kind, row.scope_key): row for row in await db.scalars(statement)}


def _all(routes: Sequence[Target]) -> set[Scope]:
    return {key for route in routes for key in _visible_scopes(route)}


def _closed(row: LlmRouteHealth, now: datetime) -> None:
    row.state = "closed"
    row.failures = 0
    row.failure_times = []
    row.window_started_at = row.updated_at = now
    row.open_until = row.last_error_kind = None
    row.open_seconds = OPEN_SECONDS


def _record_failure(row: LlmRouteHealth, failure: Failure, now: datetime) -> bool:
    now = utc_timestamp(now)
    times = [utc_timestamp(datetime.fromisoformat(value)) for value in row.failure_times]
    if not times and row.failures > 0:
        times = [utc_timestamp(row.window_started_at)] * (min(row.failures, FAILURES) - 1)
        times.append(utc_timestamp(row.updated_at))
    times.append(now)
    times.sort()
    latest = times[-1]
    if latest - now >= WINDOW:
        return False
    recent = [stamp for stamp in times[-FAILURES:] if latest - stamp < WINDOW]
    row.failure_times = [stamp.isoformat() for stamp in recent]
    row.failures = len(recent)
    row.window_started_at = recent[0]
    row.updated_at = max(latest, utc_timestamp(row.updated_at) + timedelta(microseconds=1))
    if now == latest:
        row.last_error_kind = failure.kind.value
    if row.failures < FAILURES:
        return False
    row.state = "open"
    row.open_until = latest + timedelta(seconds=OPEN_SECONDS)
    return True


class RouteHealth:
    def __init__(self, maker: Callable[[], AsyncSession] | None = None):
        self.maker = maker

    def _session(self) -> AsyncSession:
        if self.maker is None:
            return platform_session("llm.route_health")
        return platform_session("llm.route_health", maker=self.maker)

    async def snapshot(self, routes: Sequence[Target]) -> tuple[list[RouteStatus], str]:
        async with self._session() as db:
            rows = await _rows(db, _all(routes))
            return [_status(route, rows) for route in routes], _token(routes, rows)

    async def grouped(
        self, targets: dict[UUID, list[Target]]
    ) -> dict[UUID, tuple[list[RouteStatus], str]]:
        keys = {key for group in targets.values() for key in _all(group)}
        async with self._session() as db:
            rows = await _rows(db, keys)
            return {
                model_id: ([_status(route, rows) for route in routes], _token(routes, rows))
                for model_id, routes in targets.items()
            }

    async def statuses(self, routes: Sequence[Target]) -> list[RouteStatus]:
        values, _ = await self.snapshot(routes)
        return values

    async def select(
        self,
        routes: Sequence[Target],
        *,
        now: datetime | None = None,
        force: bool = True,
    ) -> Selection | None:
        if not routes:
            return None
        if not settings.llm_route_health_enabled:
            return Selection(0)
        now = now or datetime.now(UTC)
        async with self._session() as db:
            rows = await _rows(db, _all(routes))
            for index, route in enumerate(routes):
                pending = [k for k in scopes(route) if k in rows and rows[k].state != "closed"]
                if not pending:
                    return Selection(index)
                if any(
                    (end := rows[k].open_until) is None or utc_timestamp(end) > now for k in pending
                ):
                    continue
                save = await db.begin_nested()
                for key in pending:
                    h = LlmRouteHealth
                    claimed = await db.scalar(
                        update(h)
                        .where(
                            h.scope_kind == key.kind,
                            h.scope_key == key.key,
                            h.state.in_(("open", "half_open")),
                            h.open_until <= now,
                            h.updated_at == rows[key].updated_at,
                        )
                        .values(state="half_open", updated_at=now, open_until=now + PROBE_TTL)
                        .returning(h.scope_key)
                        .execution_options(synchronize_session=False)
                    )
                    if claimed is None:
                        await save.rollback()
                        break
                else:
                    await save.commit()
                    await db.commit()
                    return Selection(index, tuple((key, now) for key in pending))
                if index == 0:
                    force = False
            if not force:
                return None
            blocked = [k for k in scopes(routes[0]) if k in rows and rows[k].state != "closed"]
            if any(rows[k].state == "half_open" for k in blocked):
                return None
            return Selection(
                0, tuple((k, utc_timestamp(rows[k].updated_at)) for k in blocked), True
            )

    async def for_send(self, route: Route) -> Selection:
        active = ACTIVE_SELECTION.get()
        if active and active[0] is route:
            return active[1]
        choice = await self.select([route])
        if choice is None:
            raise unavailable()
        return choice

    async def record(
        self,
        route: Target,
        failure: Failure | None,
        *,
        probe: Selection | None = None,
        now: datetime | None = None,
    ) -> bool:
        if not settings.llm_route_health_enabled:
            return False
        affected = _affected(route, failure) if failure else None
        claims = dict(probe.claims) if probe else {}
        if affected is None and not claims:
            return False
        now = now or datetime.now(UTC)
        keys = set(claims)
        if affected is not None:
            keys.add(affected)
        excluded = False
        async with self._session() as db:
            if affected is not None and affected not in claims:
                insert = pg_insert if is_postgres(db) else sqlite_insert
                await db.execute(
                    insert(LlmRouteHealth)
                    .values(
                        scope_kind=affected.kind,
                        scope_key=affected.key,
                        window_started_at=now,
                        updated_at=now,
                    )
                    .on_conflict_do_nothing()
                )
            rows = await _rows(db, keys, lock=True)
            for key, row in rows.items():
                if key in claims and utc_timestamp(row.updated_at) != claims[key]:
                    continue
                if row.state != "closed":
                    excluded = True
                    if key not in claims:
                        continue
                    if failure is None:
                        _closed(row, now)
                        continue
                    if probe and probe.forced:
                        continue
                    if key == affected:
                        row.open_seconds = min(row.open_seconds * 2, MAX_OPEN_SECONDS)
                        row.last_error_kind = failure.kind.value
                        row.open_until = now + timedelta(seconds=row.open_seconds)
                    else:
                        row.open_until = now
                    row.state = "open"
                    row.updated_at = now
                    continue
                if failure is None or key != affected or key in claims:
                    continue
                if _record_failure(row, failure, now):
                    excluded = True
            await db.commit()
        return excluded

    @asynccontextmanager
    async def resetting(
        self, routes: Sequence[Target], if_match: str | None
    ) -> AsyncIterator[AsyncSession]:
        async with self._session() as db:
            rows = await _rows(db, _all(routes), lock=True)
            if if_match != f'"{_token(routes, rows)}"':
                raise authorization_error("stale_version")
            now = datetime.now(UTC)
            for row in rows.values():
                _closed(row, now)
            yield db
            await db.commit()
