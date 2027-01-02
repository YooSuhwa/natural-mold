"""What the team of a chat said and its agent may not be told any more.

It leaves every later request together with the answer that first read it and all that the agent
wrote after that, because those may rest on it. The questions of the person stay. A run records
what it leaves out before it sends anything and later runs take that over, so requests keep
starting alike and nothing comes back when the right does.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from uuid import UUID, uuid5

from deepagents.middleware.summarization import (
    SUMMARIZATION_EVENT_KEY,
    SUMMARIZATION_SESSION_ID_KEY,
)
from langchain.agents.middleware.types import ExtendedModelResponse, ModelRequest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.config import get_config
from sqlalchemy import DateTime, Row, Select, cast, null, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime.placed_context import branch, latest_question
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.chat_recovery.fence import (
    WITHDRAWN_KEY,
    ExecutionAuthorityUnavailable,
    ExecutionPermissionChanged,
    RunFence,
    current_run_fence,
    lock_run_fence,
    open_run_session,
    withdrawn_by,
)
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.team import Message, Split, Task, Team
from app.schemas.conversation_graph_input import agent_inbox_metadata

type Marks = Sequence["Mark"]


@dataclass(frozen=True, slots=True)
class Mark:
    """What one run left out."""

    items: dict[str, str | None] = field(default_factory=dict)
    """Where each thing first shows in the chat: the answer that read it or the tool call that
    gave it back. ``None`` if that is unknown, so nothing the agent wrote is sure."""
    until: str | None = None
    """The question that the run answered, which is the first message that stays."""


async def marks(db: AsyncSession, ctx: OrgContext, conversation_id: UUID) -> list[Mark]:
    """What the runs of this chat left out, the oldest first."""
    rows = await db.scalars(
        select(ConversationRun.metadata_json[WITHDRAWN_KEY])
        .where(
            ConversationRun.conversation_id == conversation_id,
            private_run_predicate(ctx),
            ConversationRun.metadata_json[WITHDRAWN_KEY].as_string().is_not(None),
        )
        .order_by(ConversationRun.created_at, ConversationRun.id)
    )
    return [Mark(row["items"], row.get("until")) for row in rows if row]


def _answers_a_question(run: ConversationRun) -> bool:
    """Not one that goes on from an answer, or that a member of the team started."""
    from app.team.activation import ACTIVATION
    from app.team.parking import RESUME

    return run.source != "resume" and not {RESUME, ACTIVATION} & (run.metadata_json or {}).keys()


async def leave_out(fence: RunFence, run: ConversationRun, *, again: bool) -> RunFence:
    """Settle what a run leaves out, before it sends anything. One that starts ``again`` has.

    Only a run that was asked something new leaves out more than the runs before it. The others
    go on from an answer that may rest on it, so they stop at their next check.
    """
    from app.agent_runtime.conversation_checkpointer import run_first_answer
    from app.authz.execution_lock_cursor import ExecutionProofError
    from app.conversation_gate.decisions import GateRejected
    from app.services.execution_contract.identity import ContractError
    from app.team.context import unreadable
    from app.team.sources import refers, unreadable_references

    if again:
        return fence
    ctx, conversation_id = fence.tenant, fence.conversation_id
    async with open_run_session(fence) as db:
        rows = (
            await db.execute(
                select(refers(conversation_id), Team)
                .select_from(Conversation)
                .outerjoin(
                    Team,
                    (Team.conversation_id == Conversation.id) & private_scope_predicate(Team, ctx),
                )
                .where(Conversation.id == conversation_id)
                .order_by(Team.id)
            )
        ).all()
        teams = [team for _, team in rows if team]
        if not teams and not any(refer for refer, _ in rows):
            return fence
        items: dict[str, str | None] = {}
        settled = await marks(db, ctx, conversation_id)
        for mark in settled:
            items = {**mark.items, **items}
        looks, known = _answers_a_question(run), frozenset(map(UUID, items))
        try:
            readers = await unreadable_references(db, ctx, conversation_id, known) if looks else ()
        except GateRejected as exc:
            raise ExecutionAuthorityUnavailable("Chat sources cannot be checked now") from exc
        for reader in readers:
            items[str(reader)] = await run_first_answer(db, ctx, conversation_id, reader)
    for team in teams if looks else ():
        if str(team.id) in items:
            continue
        async with open_run_session(fence) as db:
            try:
                found = await unreadable(db, ctx, team, frozenset(map(UUID, items)), active=fence)
            except (ContractError, GateRejected) as exc:
                raise ExecutionAuthorityUnavailable("Team inputs cannot be checked now") from exc
            except ExecutionProofError as exc:
                raise ExecutionPermissionChanged("Team input permission changed") from exc
            for one in found:
                items[str(one.id)] = await _shown_in(db, ctx, team, one)
    if not items:
        return fence
    async with open_run_session(fence) as db:
        if len(items) > len(known):
            await _add_remade(db, ctx, conversation_id, settled, items)
        fence = replace(fence, withdrawn=frozenset(map(UUID, items)))
        await _require_own_result(db, fence)
        row = await lock_run_fence(db, fence)
        row.metadata_json = {**(row.metadata_json or {}), WITHDRAWN_KEY: {"items": items}}
        await db.commit()
    return fence


async def _add_remade(
    db: AsyncSession, ctx: OrgContext, conversation_id: UUID, settled: Marks, items: dict[str, Any]
) -> None:
    """The runs that made an answer again and were told one that may rest on ``items``."""
    from app.agent_runtime.conversation_checkpointer import default_saver, run_first_answer
    from app.services.ag_ui_fork_checkpoints import rests_on_left_out
    from app.services.regeneration_resume import REGENERATED_KEY

    run = ConversationRun
    remade = run.metadata_json[REGENERATED_KEY]
    rows = await db.execute(
        select(run.id, remade)
        .where(
            run.conversation_id == conversation_id,
            private_run_predicate(ctx),
            remade["answer_id"].as_string().is_not(None),
        )
        .order_by(run.created_at, run.id)
    )
    for run_id, source in rows:
        if str(run_id) in items or not await rests_on_left_out(
            default_saver(),
            thread_id=str(conversation_id),
            tenant_id=ctx.tenant_id,
            checkpoint_id=source["checkpoint_id"],
            answer_id=source["answer_id"],
            withdrawn=[*settled, Mark(items)],
        ):
            continue
        if first := await run_first_answer(db, ctx, conversation_id, run_id):
            items[str(run_id)] = first


async def unshown(
    db: AsyncSession, ctx: OrgContext, conversation_id: UUID, others: Collection[UUID]
) -> dict[UUID, UUID | None]:
    """What the agent of a chat was told by ``others`` and the person may not read now, with the
    run that first read it. ``None`` if that is unknown, so no answer of the chat is sure.

    ``others``: its teams, and its runs that read something of other chats."""
    from app.authz.execution_lock_cursor import ExecutionProofError
    from app.conversation_gate.decisions import GateReason, GateRejected
    from app.services.execution_contract.identity import ContractError
    from app.team.context import authorize_conversations, unreadable
    from app.team.sources import unreadable_references

    teams = list(await db.scalars(select(Team).where(Team.id.in_(others)).order_by(Team.id)))
    found: dict[UUID, UUID | None] = {
        run: run for run in await unreadable_references(db, ctx, conversation_id)
    }
    without = frozenset(found)
    try:
        await authorize_conversations(db, ctx, teams)
        for team in teams:
            for one in await unreadable(db, ctx, team, without):
                found[one.id] = await _first_reader(db, team, one)
        return found
    except (ContractError, ExecutionProofError) as exc:
        raise GateRejected(GateReason.STALE_POLICY) from exc


async def _first_reader(db: AsyncSession, team: Team, found: Team | Message | Split) -> UUID | None:
    """The run that first went on from ``found``, or from the work that did."""
    from app.models.execution_contract import ExecutionRequest
    from app.models.independent_chat_job import IndependentChatJob

    if isinstance(found, Split):
        return found.run_id
    if isinstance(found, Message):
        reader = await db.get_one(Task, found.recipient_id)
        if reader.mode != "independent":
            return found.consuming_run_id
        if job := await db.get(IndependentChatJob, reader.delegation_id):
            return job.parent_run_id
    return (await db.get_one(ExecutionRequest, team.request_id)).root_run_id


async def _shown_in(
    db: AsyncSession, ctx: OrgContext, team: Team, found: Team | Message | Split
) -> str | None:
    """Where ``found`` first shows in the chat that ``team`` works for."""
    from app.agent_runtime.conversation_checkpointer import run_first_answer
    from app.models.conversation_child_task import ConversationChildTask
    from app.models.execution_contract import ExecutionRequest, Participant
    from app.models.independent_chat_job import IndependentChatJob

    if isinstance(found, Split):
        return found.collected_by
    request = await db.get_one(ExecutionRequest, team.request_id)
    run_id = request.root_run_id
    if isinstance(found, Message):
        reader = await db.get_one(Task, found.recipient_id)
        if reader.mode == "root" and found.model_output_id:
            return found.model_output_id
        if reader.mode == "independent":
            job = await db.get(IndependentChatJob, reader.delegation_id)
            if job and job.tool_call_id:
                return job.tool_call_id
        else:
            run_id = found.consuming_run_id
        split = await db.scalar(
            select(Split).filter_by(team_id=team.id, delegation_id=reader.delegation_id)
        )
        if split:
            return split.collected_by or split.call_id
        if reader.mode == "delegated":
            actor = await db.get_one(Participant, reader.participant_id)
            for child in await db.scalars(
                select(ConversationChildTask)
                .join(ConversationRun, ConversationRun.id == ConversationChildTask.run_id)
                .where(
                    ConversationRun.conversation_id == team.conversation_id,
                    ConversationChildTask.child_agent_id == actor.actor_agent_id,
                )
            ):
                place = uuid5(child.child_agent_id, child.checkpoint_ns)
                if uuid5(place, child.tool_call_id) == reader.delegation_id:
                    return child.tool_call_id
    return await run_first_answer(db, ctx, team.conversation_id, run_id) if run_id else None


def told(runs: Collection[Row[Any]], item: UUID, first: UUID | None) -> set[UUID]:
    """The runs of a chat that may rest on ``item``: the one that read it ``first`` and all later
    ones that did not leave it out.

    One that has shown nothing so far may still settle what it leaves out.
    """
    since = next((run.created_at for run in runs if run.id == first), None)
    found = set()
    for run in runs:
        meta = run.metadata_json or {}
        starts = run.is_active and not run.last_event_id and WITHDRAWN_KEY not in meta
        if run.id != first and (starts or item in withdrawn_by(meta)):
            continue
        if since is None or since <= run.created_at:
            found.add(run.id)
    return found


async def tainted_work(db: AsyncSession, withdrawn: Collection[UUID]) -> set[UUID]:
    """The background jobs and the other chats whose answers may rest on what is left out: a job
    that read it, and all that a run which may rest on it started, instructed or wrote to."""
    from app.authz.execution_access import utc

    if not withdrawn:
        return set()
    found: list[tuple[Team, Team | Message | Split]] = [
        (team, team) for team in await db.scalars(select(Team).where(Team.id.in_(withdrawn)))
    ]
    for model in (Message, Split):
        rows = await db.execute(
            select(Team, model).join(model, model.team_id == Team.id).where(model.id.in_(withdrawn))
        )
        found += rows.tuples()
    read = {one.recipient_id for _, one in found if isinstance(one, Message)}
    work = set(
        await db.scalars(
            select(Task.delegation_id).where(Task.mode == "independent", Task.id.in_(read))
        )
    )
    readers = select(ConversationRun).where(ConversationRun.id.in_(withdrawn))
    first: list[tuple[UUID, UUID, UUID | None, datetime | None]] = [
        (run.conversation_id, run.id, run.id, None) for run in await db.scalars(readers)
    ]
    for team, one in found:
        since = None if isinstance(one, Team) else utc(one.created_at)
        first.append((team.conversation_id, one.id, await _first_reader(db, team, one), since))
    runs = await _runs(db, {chat for chat, *_ in first})
    rests = [(told(runs[chat], item, reader), since) for chat, item, reader, since in first]
    given = await _given_away(db, {run for readers, _ in rests for run in readers})
    for readers, since in rests:
        work |= {
            key
            for key, run, started in given
            if run in readers and (since is None or started is None or utc(started) >= since)
        }
    return work


async def _runs(db: AsyncSession, chats: Collection[UUID]) -> dict[UUID, list[Row[Any]]]:
    run = ConversationRun
    columns = (run.id, run.created_at, run.metadata_json, run.is_active, run.last_event_id)
    found: dict[UUID, list[Row[Any]]] = {chat: [] for chat in chats}
    for row in await db.execute(
        select(*columns, run.conversation_id).where(run.conversation_id.in_(chats))
    ):
        found[row.conversation_id].append(row)
    return found


async def _given_away(
    db: AsyncSession, runs: Collection[UUID]
) -> Sequence[tuple[UUID, UUID, datetime | None]]:
    """The jobs and the other chats that these runs handed something to, by which run and when.
    No time for what another clock than that of the messages told."""
    from app.conversation_runs.sources import CONVERSATION_MESSAGE, PARENT_INSTRUCTION
    from app.models.conversation_run_input import ConversationRunInput
    from app.models.conversation_run_steer import ConversationRunSteer
    from app.models.independent_chat_job import IndependentChatJob as Job

    parts: list[Select[Any]] = [
        select(Job.id, Job.parent_run_id, Job.created_at).where(Job.parent_run_id.in_(runs))
    ]
    unknown = cast(null(), DateTime(timezone=True))
    for model in (ConversationRunInput, ConversationRunSteer):
        mine = model.sender_run_id.in_(runs)
        for source, key in (
            (PARENT_INSTRUCTION, model.sender_task_id),
            (CONVERSATION_MESSAGE, model.conversation_id),
        ):
            parts.append(
                select(key, model.sender_run_id, unknown).where(mine, model.source == source)
            )
    return (await db.execute(union_all(*parts))).tuples().all()


async def _require_own_result(db: AsyncSession, fence: RunFence) -> None:
    """A run that another chat started with an answer may not hand on what is left out."""
    from app.models.conversation_run_input import ConversationRunInput
    from app.services.queue_result_access import result_origins, tainted_results

    brought = await db.scalars(select(ConversationRunInput).filter_by(run_id=fence.run_id))
    if await tainted_results(db, result_origins(brought), fence.withdrawn):
        raise ExecutionPermissionChanged("Task result permission changed")


def left_out(stored: Sequence[BaseMessage], known: Marks) -> tuple[list[range], list[int]]:
    """The stretches of this branch that ``known`` leaves out, and where one starts that no run
    has closed yet."""
    at = {message.id: n for n, message in enumerate(stored) if message.id}
    for n, message in enumerate(stored):
        if isinstance(message, AIMessage):
            at |= {call["id"]: n for call in message.tool_calls if call["id"]}
    starts: dict[str, int | None] = {}
    for mark in known:
        for item, shown in mark.items.items():
            starts.setdefault(item, at.get(shown) if shown else 0)
    closed, unclosed = [], []
    for item, start in starts.items():
        if start is None:
            continue
        ends = (at[mark.until] for mark in known if item in mark.items and mark.until in at)
        end = next((end for end in ends if end >= start), None)
        if end is None:
            unclosed.append(start)
        else:
            closed.append(range(start, end))
    return closed, unclosed


async def _ranges(fence: RunFence, stored: Sequence[BaseMessage]) -> list[range]:
    async with open_run_session(fence) as db:
        known = await marks(db, fence.tenant, fence.conversation_id)
    closed, unclosed = left_out(stored, known)
    if not unclosed:
        return closed
    question = latest_question(stored)
    end = next((n for n, message in enumerate(stored) if message.id == question), -1)
    if question is None or end < max(unclosed):
        raise ExecutionPermissionChanged("Team input permission changed")
    async with open_run_session(fence) as db:
        run = await lock_run_fence(db, fence)
        mark = (run.metadata_json or {})[WITHDRAWN_KEY]
        if mark.get("until"):
            raise ExecutionPermissionChanged("Team input permission changed")
        run.metadata_json = {
            **(run.metadata_json or {}),
            WITHDRAWN_KEY: {**mark, "until": question},
        }
        await db.commit()
    return [*closed, *(range(start, end) for start in unclosed)]


def _persons(message: BaseMessage) -> bool:
    return isinstance(message, HumanMessage) and not agent_inbox_metadata(message.response_metadata)


async def ask_without(
    request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
) -> Any:
    """Ask the chat's own agent without what its run leaves out.

    This goes around the summarizer. A summary that may rest on what is left out is not used, and
    the next one is written from what stays.
    """
    from app.team.split import child_scope

    fence = current_run_fence()
    if not fence or not fence.withdrawn or child_scope.get():
        return await handler(request)
    if "|" in str(get_config().get("configurable", {}).get("checkpoint_ns")):
        return await handler(request)
    stored = branch(request)
    ranges = await _ranges(fence, stored)
    gone = {n for stretch in ranges for n in stretch if not _persons(stored[n])}
    if not gone:
        return await handler(request)
    kept = [n for n in range(len(stored)) if n not in gone]
    ids = {stored[n].id for n in gone}
    state: Any = {**request.state, "messages": [stored[n] for n in kept]}
    event = state.get(SUMMARIZATION_EVENT_KEY)
    if event and not (event := _event_of_kept(event, stored, ranges, kept)):
        state.pop(SUMMARIZATION_SESSION_ID_KEY, None)
    state[SUMMARIZATION_EVENT_KEY] = event
    response = await handler(
        request.override(
            messages=[message for message in request.messages if message.id not in ids], state=state
        )
    )
    return _event_as_stored(response, kept, len(stored))


def _event_of_kept(
    event: Any, stored: Sequence[Any], ranges: Sequence[range], kept: list[int]
) -> dict[str, Any] | None:
    """The summary counted in the messages that stay. ``None`` if it may tell what is left out:
    it covers some of it, and was written before that was left out."""
    try:
        cutoff, message_id = event["cutoff_index"], event.get("cutoff_message_id")
        found = (n for n, one in enumerate(stored) if message_id and one.id == message_id)
        moved = next(found, cutoff) - cutoff
        cutoff, written = cutoff + moved, event["created_at_index"] + moved
    except (KeyError, TypeError):
        return None
    if any(stretch.start < cutoff and written <= stretch.stop for stretch in ranges):
        return None
    first = bisect_left(kept, cutoff)
    return {
        **event,
        "cutoff_index": first,
        "cutoff_message_id": stored[kept[first]].id if first < len(kept) else None,
        "created_at_index": bisect_left(kept, written),
    }


def _event_as_stored(response: Any, kept: list[int], length: int) -> Any:
    command = response.command if isinstance(response, ExtendedModelResponse) else None
    update = command.update if command else None
    if not command or not isinstance(update, dict) or not update.get(SUMMARIZATION_EVENT_KEY):
        return response
    event = update[SUMMARIZATION_EVENT_KEY]
    places = [*kept, length]
    event = {
        **event,
        "cutoff_index": places[event["cutoff_index"]],
        "created_at_index": places[event["created_at_index"]],
    }
    return replace(
        response,
        command=replace(command, update={**update, SUMMARIZATION_EVENT_KEY: event}),
    )
