"""Raw OpenFGA decisions behind the revocation deny overlay (plan 7.3, 8.2, 8.6).

``AuthzDecisions`` owns the client, the injected condition context and the D12
overlay: every OpenFGA allow from ``check``/``batch_check``/``list_objects`` is
vetoed while a pending revocation marker applies. These raw calls are for
enforce-mode code paths and the shadow recorder only; ``AuthzService``
(``service.py``) adds the mode-aware route-facing helpers.
"""

from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from itertools import batched
from typing import TYPE_CHECKING, cast
from uuid import UUID

import anyio

from app.authz.client import AuthzUnavailable, CheckQuery, Consistency, ListQuery
from app.authz.principal import Principal
from app.authz.revocation_overlay import DbRevocationOverlay, RevocationOverlay
from app.authz.service_types import (
    AuthzClient,
    AuthzMode,
    AuthzNotConsulted,
    ShadowDecision,
    ShadowHook,
    ShadowSample,
    Verdict,
)

if TYPE_CHECKING:
    from app.authz.outbox import TupleWriter

_Answers = dict[tuple[str, str], bool]
_AGENT_CHECK_WINDOW = 4 * 50


def _utc_now() -> datetime:
    return datetime.now(UTC)


class AuthzDecisions:
    def __init__(
        self,
        client: AuthzClient,
        *,
        mode: AuthzMode,
        enforce_types: frozenset[str] = frozenset(),
        shadow_hook: ShadowHook | None = None,
        clock: Callable[[], datetime] = _utc_now,
        overlay: RevocationOverlay | None = None,
    ) -> None:
        self.mode: AuthzMode = mode
        self.enforce_types = enforce_types
        self._client = client
        self._shadow_hook = shadow_hook
        self._clock = clock
        self._overlay = overlay

    def enforces(self, resource_type: str) -> bool:
        """An empty AUTHZ_ENFORCE_TYPES enforces every type."""
        return self.mode == "enforce" and (
            not self.enforce_types or resource_type in self.enforce_types
        )

    @property
    def tuple_writer(self) -> "TupleWriter | None":
        """The client as an outbox writer for post-commit apply; ``None`` in legacy mode."""
        client = self._client
        if self.mode == "legacy" or not (hasattr(client, "write") and hasattr(client, "delete")):
            return None
        return cast("TupleWriter", client)

    def condition_context(
        self, p: Principal, *, at: datetime | None = None
    ) -> dict[str, int | str]:
        """Injected into every query so conditional tuples are always evaluable."""
        now = (at or self._clock()).astimezone(UTC)
        return {
            "current_time": now.isoformat().replace("+00:00", "Z"),
            "run_source": p.run_source,
            "user_ip": p.user_ip or "0.0.0.0",  # noqa: S104 - plan 7.3 sentinel, not a bind
        }

    def _consulted(self) -> AuthzClient:
        if self.mode == "legacy":
            raise AuthzNotConsulted("AUTHZ_MODE=legacy does not consult OpenFGA")
        return self._client

    def _query(
        self, p: Principal, permission: str, obj: str, *, at: datetime | None = None
    ) -> CheckQuery:
        return CheckQuery(
            user=p.fga(), relation=permission, object=obj, context=self.condition_context(p, at=at)
        )

    async def check(
        self,
        p: Principal,
        permission: str,
        obj: str,
        *,
        consistency: Consistency = "MINIMIZE_LATENCY",
    ) -> bool:
        query = self._query(p, permission, obj)
        allowed = await self._consulted().check(query, consistency=consistency)
        return allowed and not await self._revoked(p, [obj])

    async def batch_check(
        self,
        p: Principal,
        items: Sequence[tuple[str, str]],
        *,
        consistency: Consistency = "MINIMIZE_LATENCY",
    ) -> dict[tuple[str, str], bool]:
        """Duplicates are merged; the client splits into 50-item correlated batches."""
        return await self._vetoed(p, await self._fga_batch(p, items, consistency))

    async def permitted_principals(
        self,
        principals: Sequence[Principal],
        permission: str,
        obj: str,
        *,
        consistency: Consistency,
        deadline: float | None = None,
    ) -> set[Principal]:
        """Check many people on one object in the client's bounded OpenFGA batches."""
        checks = [(p, permission, obj) for p in principals]
        allowed = await self.permitted_checks(checks, consistency=consistency, deadline=deadline)
        return {p for p, _, _ in allowed}

    async def permitted_checks(
        self,
        checks: Sequence[tuple[Principal, str, str]],
        *,
        consistency: Consistency,
        deadline: float | None = None,
    ) -> set[tuple[Principal, str, str]]:
        """Check different actors and objects in the client's bounded OpenFGA batches."""
        unique = list(dict.fromkeys(checks))
        if not unique:
            return set()
        evaluated_at = self._clock()
        queries = [self._query(*item, at=evaluated_at) for item in unique]
        timeout = None if deadline is None else max(0.0, deadline - anyio.current_time())
        try:
            with anyio.fail_after(timeout):
                decisions = await self._consulted().batch_check(queries, consistency=consistency)
        except TimeoutError as error:
            raise AuthzUnavailable("batch_check") from error
        allowed = {item for item, yes in zip(unique, decisions, strict=True) if yes}
        allowed_pairs = {(p, obj) for p, _, obj in allowed}
        if isinstance(self._overlay, DbRevocationOverlay):
            vetoed = await self._overlay.blocked_pairs(allowed_pairs)
        else:
            vetoed = {(p, obj) for p, obj in allowed_pairs if await self._revoked(p, [obj])}
        return {(p, permission, obj) for p, permission, obj in allowed if (p, obj) not in vetoed}

    async def _fga_batch(
        self,
        p: Principal,
        items: Sequence[tuple[str, str]],
        consistency: Consistency = "MINIMIZE_LATENCY",
    ) -> _Answers:
        unique = list(dict.fromkeys(items))
        client = self._consulted()
        pages: Iterable[Sequence[tuple[str, str]]] = (unique,)
        if len(unique) > _AGENT_CHECK_WINDOW and all(obj.startswith("agent:") for _, obj in unique):
            pages = batched(unique, _AGENT_CHECK_WINDOW)
        answers: _Answers = {}
        for page in pages:
            checks = [self._query(p, permission, obj) for permission, obj in page]
            decisions = await client.batch_check(checks, consistency=consistency)
            answers.update(zip(page, decisions, strict=True))
        return answers

    async def _vetoed(self, p: Principal, answers: _Answers) -> _Answers:
        revoked = await self._revoked(p, [obj for (_, obj), ok in answers.items() if ok])
        return {item: ok and item[1] not in revoked for item, ok in answers.items()}

    async def list_objects(self, p: Principal, permission: str, type_: str) -> set[str]:
        """Small sets only; pages use candidates + filter_visible (plan 8.10)."""
        query = ListQuery(
            user=p.fga(), relation=permission, type=type_, context=self.condition_context(p)
        )
        found = set(await self._consulted().list_objects(query))
        return found - await self._revoked(p, sorted(found))

    async def _revoked(self, p: Principal, allowed: list[str]) -> frozenset[str]:
        """Allowed objects vetoed by a pending revocation marker (fails closed)."""
        if self._overlay is None or not allowed:
            return frozenset()
        return await self._overlay.blocked(p, allowed)

    async def evaluate(
        self,
        p: Principal,
        permission: str,
        obj: str,
        *,
        min_visible: str,
        resource_org_id: UUID | None,
    ) -> Verdict:
        """OpenFGA verdict per 8.4; missing/foreign resources are decided before any call."""
        if resource_org_id is None or resource_org_id != p.org_id:
            return Verdict.NOT_FOUND
        answers = await self.batch_check(p, [(min_visible, obj), (permission, obj)])
        if not answers[(min_visible, obj)]:
            return Verdict.NOT_FOUND
        return Verdict.ALLOW if answers[(permission, obj)] else Verdict.FORBIDDEN

    async def shadow_decide(self, sample: ShadowSample) -> ShadowDecision:
        """C-06 recorder: the overlaid OpenFGA verdict, flagging revocation-only vetoes."""
        p, obj, visible = sample.principal, sample.obj, sample.min_visible
        if sample.resource_org_id != p.org_id:
            return ShadowDecision(Verdict.NOT_FOUND)
        items = [(visible, obj)] if visible else []
        raw = await self._fga_batch(p, [*items, (sample.permission, obj)])
        final = await self._vetoed(p, raw)

        def verdict(answers: _Answers) -> Verdict:
            if visible and not answers[(visible, obj)]:
                return Verdict.NOT_FOUND
            return Verdict.ALLOW if answers[(sample.permission, obj)] else Verdict.FORBIDDEN

        decided = verdict(final)
        return ShadowDecision(decided, overlay_vetoed=decided is not verdict(raw))
