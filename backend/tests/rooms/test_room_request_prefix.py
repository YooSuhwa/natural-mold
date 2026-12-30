"""What a requester adds while a Room agent works, and the files they choose, stay where they
were first sent."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.room_execution_context import _ISSUER, RoomExecutionContext
from app.config import settings
from app.conversation_gate import room_model_materials, room_supplements
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_supplements import (
    read_answered_room_supplements,
    verify_room_supplement,
)
from app.feature_settings import CHAT_STEER, with_feature
from app.guardrails.rules import Rule, RuleSet
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Tenant
from app.models.room_supplement import RoomSupplement
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_command import RoomWorkCommand
from app.models.room_work_wait import RoomQuestionWait
from app.schemas.conversation_gate import ConversationGateConfig
from app.services import room_file_objects
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_file_materials import earlier_turn_files
from app.services.room_file_publications import register_file, revoke_file
from app.services.room_work import dispatch_room_assignment
from app.services.room_work_commands import advance_room_work_command
from app.storage.object_store import LocalObjectStore
from tests.anthropic_wire import THINKING, text, tool_use
from tests.claude_requests import misfit_thinking, rewritten, texts
from tests.conftest import TestSession
from tests.rooms.test_room_answer_commands import _answer_form
from tests.rooms.test_room_instruction_placement import (
    RoomWork,
    _queries,
    completed_local_run,
    scene,
    work,
)
from tests.test_conversation_gate_web_input_shapes import _publish_policy

__all__ = ["completed_local_run", "scene", "work"]

FORECAST = "Add the forecast."
SHORTER = "Make it shorter."
WRITER = "Ask writer@example.invalid."
CHAT = ("tenant_id", "org_id", "room_id", "binding_id")


@pytest.fixture
async def busy(work: RoomWork, monkeypatch: pytest.MonkeyPatch) -> RoomWork:
    """The requester may add to the work while the agent answers."""
    monkeypatch.setattr(settings, "chat_steer_enabled", True)
    monkeypatch.setattr(settings, "chat_run_execution", "api")
    async with TestSession() as db:
        tenant = await db.get_one(Tenant, work.scene.actor.tenant_id)
        tenant.settings = with_feature(tenant.settings, CHAT_STEER, True)
        await db.commit()
    return work


def _add_while_answering(work: RoomWork, *said: str) -> None:
    """Each text arrives while one of the next requests is answered, and gets its own answer."""

    def adding(words: str) -> Callable[[], Any]:
        async def add() -> None:
            async with TestSession() as db:
                attempt = await db.scalar(
                    select(RoomAssignment.id).where(RoomAssignment.status == "running")
                )
            await work.send("room_followup", assignmentId=str(attempt), text=words)

        return add

    work.wire.script = [[THINKING, text(f"초안 {at}")] for at in range(len(said) + 1)]
    now = len(work.wire.requests)
    work.wire.meanwhile = {now + at: adding(words) for at, words in enumerate(said)}


async def _answer(work: RoomWork, attempt: UUID, words: str) -> None:
    """The requester answers the question of the paused run, and the work goes on."""
    room = work.scene.room.id
    async with TestSession() as db:
        waits = select(RoomQuestionWait.id).where(RoomQuestionWait.assignment_id == attempt)
        wait = (await db.scalars(waits)).one()
        await project_room_statuses(db, work.scene.actor, room)
        await db.commit()
    token = await _answer_form(work.scene, attempt, wait)
    form = {"waitId": str(wait), "answerToken": token, "answer": {"kind": "text", "text": words}}
    await work.send("room_answer", assignmentId=str(attempt), **form)
    async with TestSession() as db:
        await dispatch_room_assignment(db, attempt, authz=work.scene.authz)
        await db.commit()
        latest = select(ConversationRunInput).order_by(ConversationRunInput.created_at.desc())
        resumed = await db.scalar(latest.limit(1))
        assert resumed and resumed.run_id
    await work.finish(resumed.id, resumed.run_id)


@pytest.fixture
def chats(monkeypatch: pytest.MonkeyPatch) -> list[RoomExecutionContext]:
    """The run that each model call belongs to."""
    seen: list[RoomExecutionContext] = []

    async def read(db: AsyncSession, room: RoomExecutionContext) -> Any:
        seen.append(room)
        return await earlier_turn_files(db, room)

    monkeypatch.setattr(room_model_materials, "earlier_turn_files", read)
    return seen


async def test_what_was_added_stays_in_front_of_the_answer_it_was_sent_for(busy: RoomWork) -> None:
    _add_while_answering(busy, FORECAST, SHORTER)
    attempt = await busy.ask("Summarize the first draft")
    _add_while_answering(busy, "Name the source.")
    attempt = await busy.go_on(attempt, "Add the second note")
    await busy.go_on(attempt, "Add the third note")

    requests = busy.wire.requests
    assert len(requests) == 6 and not rewritten(requests) and not misfit_thinking(requests)
    said = texts(requests[-1])
    assert [said.count(words) for words in (FORECAST, SHORTER, "Name the source.")] == [1, 1, 1]


async def test_what_was_added_before_a_question_is_still_there_after_the_answer(
    busy: RoomWork,
) -> None:
    _add_while_answering(busy, FORECAST)
    busy.wire.script[1] = [THINKING, tool_use("ask_user", {"question": "Which day works?"})]
    attempt = await busy.ask("Summarize the first draft", ends="interrupted")
    await busy.send("room_followup", assignmentId=str(attempt), text=SHORTER)
    await _answer(busy, attempt, "Friday")
    await busy.go_on(attempt, "Add the third note")

    assert len(busy.wire.requests) == 4 and not rewritten(busy.wire.requests)
    said = texts(busy.wire.requests[-1])
    assert [said.count(words) for words in (FORECAST, SHORTER)] == [1, 1]


async def test_a_retry_keeps_what_was_answered_and_never_repeats_what_was_not(
    busy: RoomWork,
) -> None:
    _add_while_answering(busy, FORECAST, SHORTER)
    busy.wire.script[2] = [tool_use("no_such_tool", {})]
    attempt = await busy.ask("Summarize the first draft", ends="failed")
    async with TestSession() as db:
        failed = await db.get_one(RoomAssignment, attempt)
        asked = await db.get_one(RoomRequest, failed.request_id)
    retry = {"messageId": str(asked.message_id), "expectedVersion": failed.input_version}
    await busy.send("room_retry", assignmentId=str(attempt), **retry)
    async with TestSession() as db:
        command = await db.scalar(
            select(RoomWorkCommand.id).where(RoomWorkCommand.operation == "retry")
        )
        assert command
        await advance_room_work_command(db, command, authz=busy.scene.authz)
        await db.commit()
        current = select(RoomAssignment.id).where(RoomAssignment.is_current)
        renewed = (await db.scalars(current)).one()
    assert renewed != attempt
    await busy.run(renewed)

    first, second, third, again = map(texts, busy.wire.requests)
    assert third[: len(second)] == second and again[: len(second)] == second
    assert (third.count(SHORTER), again.count(SHORTER)) == (1, 0)
    assert (second.count(FORECAST), again.count(FORECAST)) == (1, 1)


def _refuse_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    rule = Rule("email", ("common",), frozenset(["llm_send"]), "block", frozenset(["EMAIL"]))
    rules = RuleSet("no addresses", 1, (rule,))
    for module in ("runtime_agent_preparation", "prepared_run_input_builder"):
        monkeypatch.setattr(f"app.agent_runtime.{module}.effective_rules", lambda _: rules)


async def test_what_was_added_is_masked_the_same_way_in_each_request(busy: RoomWork) -> None:
    async with TestSession() as db:
        await _publish_policy(db, ConversationGateConfig(web_mode="enforce"))
    _add_while_answering(busy, WRITER, SHORTER)
    attempt = await busy.ask("Summarize the first draft")
    await busy.go_on(attempt, "Add the second note")

    assert not rewritten(busy.wire.requests)
    assert "writer@example.invalid" not in str(busy.wire.requests)
    assert sum(words.startswith("Ask ") for words in texts(busy.wire.requests[-1])) == 1


@pytest.mark.parametrize("missing", ["rule", "admission"])
async def test_what_may_no_longer_be_sent_is_left_out_and_the_work_goes_on(
    busy: RoomWork, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    _add_while_answering(busy, WRITER, SHORTER)
    attempt = await busy.ask("Summarize the first draft")
    if missing == "rule":
        _refuse_addresses(monkeypatch)
    else:

        def verify(row: RoomSupplement, *admission: Any) -> None:
            if row.body == WRITER:
                raise GateRejected(GateReason.INVALID_ADMISSION)
            verify_room_supplement(row, *admission)

        monkeypatch.setattr(room_supplements, "verify_room_supplement", verify)
    await busy.go_on(attempt, "Add the second note")

    before, after = texts(busy.wire.requests[-2]), texts(busy.wire.requests[-1])
    assert (before.count(WRITER), after.count(WRITER)) == (1, 0)
    assert after.count(SHORTER) == 1


async def test_what_was_added_belongs_to_one_agents_chat_and_its_requester(
    busy: RoomWork, chats: list[RoomExecutionContext]
) -> None:
    agents = [{"kind": "agent", "id": str(agent.id)} for agent in busy.scene.agents]
    receipt = await busy.send("room_post", text="Summarize the draft", recipientIds=agents)
    ids = receipt["assignmentIds"]
    assert isinstance(ids, list)
    _add_while_answering(busy, FORECAST)
    for ident in ids:
        await busy.run(UUID(ident))
    assert FORECAST not in str(busy.wire.requests[2])

    own, other = chats[0], chats[-1]
    async with TestSession() as db:
        assert [row.body for row in await read_answered_room_supplements(db, own)] == [FORECAST]
        assert not await read_answered_room_supplements(db, other)
        for field in (*CHAT, "user_id", "member_period_id", "request_id", "task_id"):
            stranger = replace(own, issuer=_ISSUER, **{field: uuid4()})
            assert not await read_answered_room_supplements(db, stranger), field


@dataclass
class Shelf:
    """The files of the room."""

    work: RoomWork

    async def add(self, name: str) -> str:
        async with TestSession() as db:
            file, _ = await register_file(
                db,
                self.work.scene.actor,
                room_id=self.work.scene.room.id,
                command_id=uuid4(),
                filename=f"{name}.txt",
                media_type="text/plain",
                content=f"Contents of {name}".encode(),
                authz=self.work.scene.authz,
            )
            await db.commit()
        return str(file.id)

    async def withdraw(self, file: str) -> None:
        async with TestSession() as db:
            await revoke_file(
                db,
                self.work.scene.actor,
                room_id=self.work.scene.room.id,
                version_id=UUID(file),
                command_id=uuid4(),
                authz=self.work.scene.authz,
            )
            await db.commit()


@pytest.fixture
def shelf(work: RoomWork, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Shelf:
    store = LocalObjectStore(tmp_path / "objects")
    monkeypatch.setattr(room_file_objects, "get_object_store", lambda: store)
    return Shelf(work)


async def test_files_stay_in_front_of_the_question_they_were_first_sent_with(
    work: RoomWork, shelf: Shelf
) -> None:
    rules, draft, manual = [await shelf.add(name) for name in ("rules", "draft", "manual")]
    await work.instruct("Follow the rules.", fileVersionIds=[rules])
    attempt = await work.ask("Summarize the draft", fileVersionIds=[draft])
    attempt = await work.go_on(attempt, "Add the second note")
    await work.instruct("Follow the manual.", fileVersionIds=[manual])
    attempt = await work.go_on(attempt, "Add the third note")

    assert not rewritten(work.wire.requests) and not misfit_thinking(work.wire.requests)
    said = texts(work.wire.requests[-1])
    first, second, third = [i for i, words in enumerate(said) if "Summarize the draft" in words]
    at = {name: said.index(f"Contents of {name}") for name in ("rules", "draft", "manual")}
    assert max(at["rules"], at["draft"]) < first < second < at["manual"] < third
    assert sum(words.startswith("Contents of") for words in said) == 3

    await shelf.withdraw(rules)
    await work.go_on(attempt, "Add the fourth note")
    left = texts(work.wire.requests[-1])
    gone = {"User-selected reference file: rules.txt", "Contents of rules"}
    assert left[:-1] == [words for words in said if words not in gone]


async def test_files_that_were_added_together_with_words_keep_their_place(
    busy: RoomWork, shelf: Shelf
) -> None:
    draft = await shelf.add("draft")
    _add_while_answering(busy, FORECAST)
    attempt = await busy.ask("Summarize the draft", fileVersionIds=[draft])
    await busy.go_on(attempt, "Add the second note")

    assert len(busy.wire.requests) == 3 and not rewritten(busy.wire.requests)
    said = texts(busy.wire.requests[-1])
    assert [said.count(words) for words in ("Contents of draft", FORECAST)] == [1, 1]


async def test_a_kept_file_that_a_rule_refuses_now_is_left_out(
    work: RoomWork, shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    contact = await shelf.add("writer@example.invalid")
    await work.instruct("Follow the rules.", fileVersionIds=[contact])
    attempt = await work.ask("Summarize the draft")
    await work.instruct("Follow the manual.", fileVersionIds=[])
    attempt = await work.go_on(attempt, "Add the second note")
    _refuse_addresses(monkeypatch)
    await work.go_on(attempt, "Add the third note")

    sent = ["Contents of writer" in str(request) for request in work.wire.requests]
    assert sent == [True, True, False]


async def test_files_of_earlier_turns_are_found_at_once_and_only_for_the_same_chat(
    work: RoomWork, shelf: Shelf, chats: list[RoomExecutionContext]
) -> None:
    draft = await shelf.add("draft")
    attempt = await work.ask("Summarize the draft", fileVersionIds=[draft])
    for number in range(4):
        attempt = await work.go_on(attempt, f"Add note {number}")

    asked = []
    async with TestSession() as db:
        for number, chat in enumerate(chats):
            with _queries() as queries:
                turns = await earlier_turn_files(db, chat)
            asked.append(len(queries))
            assert [files for _, files in turns] == [{UUID(draft)}] * number
        assert asked[1] == asked[-1], asked
        for field in CHAT:
            stranger = replace(chats[-1], issuer=_ISSUER, **{field: uuid4()})
            assert not await earlier_turn_files(db, stranger), field
