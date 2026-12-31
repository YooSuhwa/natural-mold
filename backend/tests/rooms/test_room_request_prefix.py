"""What a requester adds while a Room agent works, and the files they choose, stay where they
were first sent."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from langchain.agents.middleware.types import ModelRequest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import moldy_budget
from app.agent_runtime.moldy_budget import MainInputLimitMissing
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
from app.models.agent import Agent
from app.models.conversation_run_input import ConversationRunInput
from app.models.model import Model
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

    async def add(self, name: str, size: int = 0) -> str:
        return await self.write(name, f"Contents of {name}".ljust(size, "."))

    async def write(self, name: str, words: str) -> str:
        async with TestSession() as db:
            file, _ = await register_file(
                db,
                self.work.scene.actor,
                room_id=self.work.scene.room.id,
                command_id=uuid4(),
                filename=f"{name}.txt",
                media_type="text/plain",
                content=words.encode(),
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
    assert left[:-2] == [words for words in said if words not in gone]


@pytest.mark.parametrize("goes_on", ["tool", "words"])
async def test_files_keep_their_place_when_words_were_added_and_the_agent_goes_on(
    busy: RoomWork, shelf: Shelf, goes_on: str
) -> None:
    draft = await shelf.add("draft")
    _add_while_answering(busy, FORECAST, *([SHORTER] if goes_on == "words" else []))
    if goes_on == "tool":
        plan = {"todos": [{"content": "Check the numbers", "status": "in_progress"}]}
        busy.wire.script[1:] = [[THINKING, tool_use("write_todos", plan)], [text("완성")]]
    attempt = await busy.ask("Summarize the draft", fileVersionIds=[draft])
    await busy.go_on(attempt, "Add the second note")

    assert len(busy.wire.requests) == 4 and not rewritten(busy.wire.requests)
    assert not misfit_thinking(busy.wire.requests)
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


def _files(work: RoomWork) -> list[list[str]]:
    """The names of the files in each request."""
    title = "User-selected reference file: "
    return [
        [words.removeprefix(title) for words in texts(request) if words.startswith(title)]
        for request in work.wire.requests
    ]


async def _follow(work: RoomWork, *turns: list[str]) -> None:
    """One question after the other, each with the files that the instructions name then."""
    attempt = None
    for number, files in enumerate(turns):
        await work.instruct(f"Follow these rules, edition {number}.", fileVersionIds=files)
        asked = f"Add note {number}"
        attempt = await (work.go_on(attempt, asked) if attempt else work.ask(asked))


async def test_older_files_leave_together_once_they_take_too_much_room(
    work: RoomWork, shelf: Shelf
) -> None:
    await _follow(work, *[[await shelf.add(f"{number}", 100_000)] for number in range(6)])
    sent = ["0", "0 1", "0 1 2", "2 3", "2 3 4", "4 5"]
    assert _files(work) == [[f"{number}.txt" for number in names.split()] for names in sent]
    assert list(rewritten(work.wire.requests)) == [3, 5]
    assert not misfit_thinking(work.wire.requests)


async def test_a_file_in_use_stays_and_one_that_left_comes_back_with_the_new_question(
    work: RoomWork, shelf: Shelf
) -> None:
    manual, a, b, c, d = [await shelf.add(name, 100_000) for name in ("manual", *"abcd")]
    await _follow(work, [manual], [manual, a], [manual, b], [manual, c], [manual, d], [manual, a])
    sent = ["manual", "manual a", "manual a b", "manual a b c", "manual c d", "manual c d a"]
    names = [[f"{name}.txt" for name in one.split()] for one in sent]
    assert _files(work) == names
    assert list(rewritten(work.wire.requests)) == [4]


async def test_a_kept_file_never_makes_a_request_too_long_for_the_model(
    work: RoomWork, shelf: Shelf
) -> None:
    async with TestSession() as db:
        agent = await db.get_one(Agent, work.scene.agents[0].id)
        (await db.get_one(Model, agent.model_id)).context_window = 200_000
        await db.commit()
    old, new = await shelf.add("old", 30_000), await shelf.add("new", 60_000)
    await _follow(work, [old], [], [new], [])
    assert _files(work) == [["old.txt"], ["old.txt"], ["new.txt"], []]


@pytest.mark.parametrize("words", ["", "The old rules."])
async def test_a_kept_file_is_left_out_when_the_limit_of_the_model_is_unknown(
    work: RoomWork, shelf: Shelf, monkeypatch: pytest.MonkeyPatch, words: str
) -> None:
    def unknown(request: ModelRequest) -> int:
        raise MainInputLimitMissing

    monkeypatch.setattr(moldy_budget, "cap", unknown)
    old, new = await shelf.write("old", words), await shelf.add("new")
    await _follow(work, [old], [], [new], [])
    assert _files(work) == [["old.txt"], [], ["new.txt"], []]


async def _change_settings(work: RoomWork) -> None:
    """The company saves a setting that has nothing to do with what may be sent."""
    async with TestSession() as db:
        tenant = await db.get_one(Tenant, work.scene.actor.tenant_id)
        tenant.settings = {**(tenant.settings or {}), "unrelated": True}
        await db.commit()


@pytest.mark.parametrize("change", ["withdrawn", "withdrawn after the first check", "settings"])
@pytest.mark.parametrize("needed", [False, True])
async def test_a_change_on_the_way_ends_the_work_only_when_the_question_needs_the_file(
    work: RoomWork, shelf: Shelf, monkeypatch: pytest.MonkeyPatch, change: str, needed: bool
) -> None:
    old, new = await shelf.add("old"), await shelf.add("new")
    await work.instruct("Follow the old rules.", fileVersionIds=[old])
    attempt = await work.ask("Summarize the draft")
    await work.instruct("Follow the new rules.", fileVersionIds=[new] if needed else [])
    really_check = room_model_materials.recheck_material_bytes
    changed = []

    async def check(db: AsyncSession, room: RoomExecutionContext) -> None:
        if change != "withdrawn":
            await really_check(db, room)
        if not changed:
            changed.append(change)
            if change == "settings":
                await _change_settings(work)
            else:
                await shelf.withdraw(new if needed else old)
        if change == "withdrawn":
            await really_check(db, room)

    monkeypatch.setattr(room_model_materials, "recheck_material_bytes", check)
    fields = {"assignmentId": str(attempt), "text": "Add the second note"}
    receipt = await work.send("room_followup", **fields)
    ends = "failed" if needed else "completed"
    await work.run(UUID(str(receipt["assignmentId"])), ends=ends)
    left = [["old.txt"]] if change == "settings" else [[]]
    assert changed and _files(work)[1:] == ([] if needed else left)


@pytest.mark.parametrize("needed", [False, True])
async def test_a_file_stays_when_the_company_changes_other_settings_meanwhile(
    busy: RoomWork, shelf: Shelf, needed: bool
) -> None:
    await busy.instruct("Follow the rules.", fileVersionIds=[await shelf.add("rules")])
    attempt = await busy.ask("Summarize the draft")
    if not needed:
        await busy.instruct("Be brief.", fileVersionIds=[])
    plan = {"todos": [{"content": "Check the numbers", "status": "in_progress"}]}
    busy.wire.script = [[THINKING, tool_use("write_todos", plan)], [text("완성")]]
    busy.wire.meanwhile = {1: lambda: _change_settings(busy)}
    await busy.go_on(attempt, "Add the second note")
    assert _files(busy) == [["rules.txt"]] * 3 and not rewritten(busy.wire.requests)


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
