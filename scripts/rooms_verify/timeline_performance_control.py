"""Paired ordinary 1:1 control for the Rooms subscriber SQL and chat latency measurements."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from app.authz.org_context import OrgContext
from app.database import tenant_session
from app.guardrails.pinning import pin_run_guardrails
from app.models.conversation import Conversation
from app.services import conversation_run_service
from app.services.ag_ui_read_target import resolve_web_read_policy
from journal_fixture import JournalFixture
from solo import _turn
from sqlalchemy import select
from timeline_client import frames
from work_fixture_seed import _isolated_admin

if TYPE_CHECKING:
    import httpx


_OWNER = "rooms-baseline-writer"  # JournalFixture.close also checks this ownership.


@dataclass
class OrdinarySubscription:
    actor: Any
    journal: JournalFixture
    opened_ns: int = 0
    closed_ns: int = 0

    async def read(self, client: httpx.AsyncClient, ready: asyncio.Future[None]) -> None:

        path = f"/api/conversations/{self.journal.conversation_id}/ag-ui/stream"
        try:
            async with client.stream(
                "GET", path, params={"runId": self.journal.public_id}, timeout=None
            ) as reply:
                reply.raise_for_status()
                if "text/event-stream" not in reply.headers.get("content-type", ""):
                    raise ValueError("The ordinary stream did not return SSE")
                async for event in frames(reply):
                    if event["type"] == "RUN_STARTED" and not self.opened_ns:
                        if (
                            event["threadId"] != self.journal.conversation_id
                            or event["runId"] != self.journal.public_id
                        ):
                            raise ValueError("Ordinary reader observed a different run")
                        self.opened_ns = time.monotonic_ns()
                        ready.set_result(None)
                    elif event["type"] in {"RUN_ERROR", "RUN_FINISHED"}:
                        raise ValueError(f"Ordinary control unexpectedly returned {event['type']}")
                raise ConnectionError("Ordinary control stream ended before the measurement")
        except Exception as exc:
            if not ready.done():
                ready.set_exception(exc)
            raise
        finally:
            self.closed_ns = time.monotonic_ns()


async def _ordinary(actor: Any, mode: str) -> OrdinarySubscription:
    scope = OrgContext(actor.org_id, actor.tenant_id, actor.user_id)
    async with tenant_session(scope) as db:
        conversation = await db.scalar(
            select(Conversation).where(
                Conversation.id == actor.conversation_id,
                Conversation.user_id == actor.user_id,
                Conversation.agent_id == actor.agent_id,
                Conversation.org_id == actor.org_id,
                Conversation.tenant_id == actor.tenant_id,
                Conversation.source.in_(("draft", "ui")),
            )
        )
        if conversation is None:
            raise ValueError("Missing the cohort member’s ordinary conversation")
        web, policy = await resolve_web_read_policy(db, conversation, scope)
        if not web or (policy.mode if policy else "off") != mode:
            raise ValueError("Matched control must use the same effective policy")
        run = await conversation_run_service.create_run(
            db,
            conversation_id=conversation.id,
            agent_id=actor.agent_id,
            context=scope,
            source="chat",
            input_preview=None,
        )
        await conversation_run_service.transition_run(db, run, "running", worker_instance_id=_OWNER)
        pinned = await pin_run_guardrails(
            db,
            run_id=run.id,
            conversation_id=conversation.id,
            context=scope,
            agent_id=actor.agent_id,
            runtime_profile="standard",
            resume=False,
            admission_policy=policy,
        )
        if pinned.conversation_gate != policy:
            raise ValueError("Ordinary run does not carry the measured display policy")
        journal = JournalFixture(conversation.id, run.id, scope, policy)
        await db.commit()
    await journal.append()
    return OrdinarySubscription(actor, journal)


async def _heartbeat(rows: Sequence[OrdinarySubscription]) -> None:
    while True:
        for row in rows:
            actor = row.actor
            async with tenant_session(
                OrgContext(actor.org_id, actor.tenant_id, actor.user_id)
            ) as db:
                alive = await conversation_run_service.heartbeat_run(
                    db, UUID(row.journal.public_id), worker_instance_id=_OWNER
                )
                if not alive:
                    raise RuntimeError("An ordinary control lost its measurement run")
                await db.commit()
        await asyncio.sleep(3)


@asynccontextmanager
async def ordinary_subscriptions(
    api_url: str, readers: Sequence[Any], *, mode: str, same_account: bool = False
) -> AsyncIterator[list[OrdinarySubscription]]:
    _isolated_admin(api_url)
    if not (1 <= len(readers) <= 100):
        raise ValueError("Unexpected size for the isolated reader cohort")
    if len({actor.user_id for actor in readers}) != len(readers):
        raise ValueError("Duplicate reader identity in the independent cohort")
    rows: list[OrdinarySubscription] = []
    tasks: list[asyncio.Task[None]] = []
    async with asyncio.TaskGroup() as background:
        try:
            # Admission and heartbeat setup occur before the sampled idle window.
            # Renew early rows during setup as each account has a distinct active run.
            tasks.append(background.create_task(_heartbeat(rows)))
            for actor in readers[:1] if same_account else readers:
                rows.append(await _ordinary(actor, mode))
            connections = (
                [OrdinarySubscription(rows[0].actor, rows[0].journal) for _ in readers]
                if same_account
                else rows
            )
            for i, row in enumerate(connections):
                ready = asyncio.get_running_loop().create_future()
                tasks.append(background.create_task(row.read(row.actor.client(i % 2), ready)))
                await asyncio.wait_for(ready, 30)
            yield connections
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for row in rows:
                await row.journal.close()


async def normal_turn(actor: Any, replica: int, mode: str) -> dict[str, float]:
    return await _turn(actor.client(replica), str(actor.agent_id), mode)
