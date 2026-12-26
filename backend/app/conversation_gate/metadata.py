"""Project owned web-chat titles before returning or searching them."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import partial
from typing import Protocol, Self

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.message_usage import checked_usage_fields
from app.conversation_gate.policy import GatePolicy, current_web_output_policy
from app.conversation_gate.snapshot import protect_run_metadata
from app.conversation_runs.sources import web_input_path
from app.models.conversation import Conversation
from app.schemas.conversation import ConversationSort
from app.schemas.conversation_run import ConversationRunHistoryResponse, ConversationRunResponse
from app.services.ag_ui_read_target import conversation_output_policy
from app.services.chat.conversation_pages import (
    ConversationCursorScope,
    _encode_conversation_cursor,
)

Page = tuple[list[Conversation], str | None, bool]


class _LoadPage(Protocol):
    def __call__(
        self, *, limit: int, cursor: str | None, q: str | None, sort: ConversationSort
    ) -> Awaitable[Page]: ...


async def visible_run_metadata[T: ConversationRunResponse](
    db: AsyncSession, conversation: Conversation, context: OrgContext, run: T
) -> T:
    policy = await conversation_output_policy(db, conversation, context)
    if policy is None or policy.mode == "off":
        return run
    projected = protect_run_metadata(run)
    if projected is None:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    if (
        isinstance(run, ConversationRunHistoryResponse)
        and isinstance(projected, ConversationRunHistoryResponse)
        and run.model_name
    ):
        usage = await checked_usage_fields(
            policy, {"response_metadata": {"model_name": run.model_name}}
        )
        projected.model_name = usage.get("response_metadata", {}).get("model_name")
    return projected


class VisibleTitles:
    """Request-local checked text. A search must match the same text the reader sees."""

    def __init__(self, policy: GatePolicy | None) -> None:
        self.policy = policy if policy and policy.mode != "off" else None
        self._lookup: Callable[[], Awaitable[GatePolicy | None]] | None = None
        self._checked: dict[str, str | None] = {}

    @classmethod
    async def for_list(
        cls, db: AsyncSession, context: OrgContext, *, profile: str = "standard"
    ) -> Self:
        if web_input_path("ui", profile) != "web_ingress":
            return cls(None)
        return await cls._load(partial(current_web_output_policy, db, context.tenant_id))

    @classmethod
    async def for_conversation(
        cls, db: AsyncSession, row: Conversation, context: OrgContext
    ) -> Self:
        return await cls._load(partial(conversation_output_policy, db, row, context))

    @classmethod
    async def _load(cls, lookup: Callable[[], Awaitable[GatePolicy | None]]) -> Self:
        result = cls(await lookup())
        result._lookup = lookup
        return result

    async def confirm(self, db: AsyncSession, context: OrgContext) -> None:
        if self._lookup is None:
            return
        if self.policy is not None:
            await require_private_actor(db, context)
        current = await self._lookup()
        if (current.version if current and current.mode != "off" else None) != (
            self.policy.version if self.policy else None
        ):
            raise GateRejected(GateReason.STALE_POLICY)

    async def title(self, raw: str | None) -> str | None:
        policy = self.policy
        if not raw or policy is None:
            return raw
        if raw not in self._checked:
            if (
                len(raw) == 40
                and raw.endswith("...")
                and (
                    policy.mode == "enforce"
                    or any(r.direction == "egress" for r in policy.minimums)
                )
            ):
                return None
            try:
                self._checked[raw] = await inspect_text(policy, raw, direction="egress")
            except GateRejected as exc:
                if exc.reason != GateReason.POLICY_BLOCKED:
                    raise
                self._checked[raw] = None
        return self._checked[raw]

    async def page(
        self,
        load: _LoadPage,
        *,
        scope: ConversationCursorScope,
        limit: int,
        cursor: str | None,
        q: str | None,
        sort: ConversationSort,
    ) -> Page:
        term = (q or "").strip().casefold()
        if not term or self.policy is None:
            return await load(limit=limit, cursor=cursor, q=q, sort=sort)

        candidates, next_cursor, has_more = await load(limit=100, cursor=cursor, q=None, sort=sort)
        matches = []
        for row in candidates:
            title = await self.title(row.title)
            if title and term in title.casefold():
                if len(matches) == limit:
                    return (
                        matches,
                        _encode_conversation_cursor(matches[-1], scope=scope, sort=sort),
                        True,
                    )
                matches.append(row)
        return matches, next_cursor, has_more
