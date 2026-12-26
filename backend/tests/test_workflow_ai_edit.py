"""Workflow W5: AI editing proposes edit commands; nothing is saved until the person accepts."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.token_usage import TokenUsage
from app.models.workflow import Workflow
from app.services.system_credential_resolver import SystemModelNotConfiguredError
from app.workflows import ai_edit
from app.workflows.ai_edit import (
    AddNode,
    Connect,
    RemoveNode,
    SetInputs,
    UpdateNode,
    apply_commands,
)
from app.workflows.definition import WorkflowDefinition, empty_definition
from tests.authz.e07_support import platform_model
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, seed_agent
from tests.workflow_fixtures import inquiry_workflow, ref, text

BASE = "/api/workflows"


class Cut(dict[str, Any]):
    """Tool arguments that the output limit cut: they parse, but the end is missing."""


class FakeModel:
    """Answers each turn with the next prepared tool arguments; keeps what it was shown."""

    def __init__(self, *answers: dict[str, Any] | None) -> None:
        self.answers = list(answers)
        self.seen: list[list[Any]] = []

    async def __call__(self, messages: list[Any]) -> ai_edit.ModelTurn:
        self.seen.append(list(messages))
        args = self.answers.pop(0)
        call_id = f"call-{len(self.seen)}"
        raw = AIMessage(
            content="",
            tool_calls=[{"name": "WorkflowEdit", "args": args or {}, "id": call_id}],
            response_metadata={"finish_reason": "length" if isinstance(args, Cut) else "stop"},
        )
        return ai_edit.ModelTurn(args, raw, call_id, tokens_in=100, tokens_out=20)


@pytest.fixture(autouse=True)
def spend(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Spend rows go to the daily aggregate through their own sessions; keep what is sent."""
    sent: list[Any] = []

    async def fake_flush(_tenant_id: Any, entries: list[Any]) -> None:
        sent.extend(entries)

    monkeypatch.setattr("app.services.spend_flush.flush_tenant", fake_flush)
    return sent


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> list[FakeModel]:
    holder: list[FakeModel] = []

    async def system_edit_model(_context: Any) -> tuple[FakeModel, str]:
        return holder[0], "fake-edit-model"

    monkeypatch.setattr(ai_edit, "system_edit_model", system_edit_model)
    return holder


def agent_node(node_id: str, agent_id: str, prompt: list[Any] | None = None) -> dict[str, Any]:
    return {
        "id": node_id,
        "type": "agent",
        "label": "분류",
        "agent_id": agent_id,
        "prompt": prompt or [text("분류: "), ref("input", "/inquiry")],
        "output_schema": {
            "type": "object",
            "properties": {"category": {"type": "string"}},
            "required": ["category"],
        },
    }


def build(agent_id: str) -> dict[str, Any]:
    """start → classify → done, with one input."""
    return {
        "kind": "edit",
        "message": "문의를 분류해 결과로 내보냅니다.",
        "plan": ["입력 추가", "분류 단계", "출력"],
        "commands": [
            {"op": "set_inputs", "inputs": [{"name": "inquiry", "type": "string"}]},
            {"op": "add_node", "node": agent_node("classify", agent_id)},
            {
                "op": "add_node",
                "node": {
                    "id": "done",
                    "type": "output",
                    "label": "출력",
                    "fields": {"category": [ref("classify", "/category")]},
                },
            },
            {"op": "connect", "from": "start", "to": "classify"},
            {"op": "connect", "from": "classify", "to": "done"},
        ],
    }


async def _create(client: AsyncClient) -> dict[str, Any]:
    response = await client.post(BASE, json={"name": "문의 처리"})
    assert response.status_code == 201, response.text
    return response.json()


async def _assist(
    db: AsyncSession,
    workflow: dict[str, Any],
    message: str,
    *,
    history: list[tuple[str, str]] | None = None,
) -> ai_edit.Proposal:
    return await ai_edit.assist(
        db,
        unit_context(TEST_USER_ID),
        uuid.UUID(workflow["id"]),
        revision=workflow["draft_revision"],
        request=message,
        history=history or [],
    )


@pytest.mark.asyncio
async def test_a_proposal_saves_nothing_until_it_is_accepted(
    client: AsyncClient, db: AsyncSession, model: list[FakeModel], spend: list[Any]
) -> None:
    _, _, agent = await seed_agent(db)
    await db.commit()
    await platform_model(
        db,
        "fake-edit-model",
        cost_per_input_token=Decimal("0.001"),
        cost_per_output_token=Decimal("0.002"),
    )
    workflow = await _create(client)
    model.append(FakeModel(build(str(agent.id))))

    proposal = await _assist(db, workflow, "문의를 분류해서 결과로 내보내 줘")
    assert proposal.kind == "proposal" and proposal.issues == []
    assert proposal.plan == ["입력 추가", "분류 단계", "출력"]
    assert proposal.definition is not None
    assert [n["id"] for n in proposal.definition["nodes"]] == ["start", "classify", "done"]

    stored = await db.get(Workflow, uuid.UUID(workflow["id"]))
    assert stored is not None
    await db.refresh(stored)
    assert stored.draft_revision == 1
    assert [n["type"] for n in stored.draft_definition["nodes"]] == ["start"]

    saved = await client.put(
        f"{BASE}/{workflow['id']}/draft",
        json={"revision": workflow["draft_revision"], "definition": proposal.definition},
    )
    assert saved.status_code == 200
    issues = (await client.get(f"{BASE}/{workflow['id']}/issues")).json()["issues"]
    assert issues == []

    (usage,) = (await db.execute(sa.select(TokenUsage))).scalars().all()
    assert (usage.model_name, usage.prompt_tokens, usage.completion_tokens) == (
        "fake-edit-model",
        100,
        20,
    )
    assert (usage.caller_user_id, usage.invoker_type, usage.conversation_id) == (
        TEST_USER_ID,
        "user",
        None,
    )
    ((entry),) = spend
    assert (entry.user_id, entry.tokens_in, entry.tokens_out) == (TEST_USER_ID, 100, 20)
    assert usage.estimated_cost == entry.cost_usd == Decimal("0.14")


@pytest.mark.asyncio
async def test_the_model_sees_the_draft_and_runnable_agents_only(
    client: AsyncClient, db: AsyncSession, model: list[FakeModel]
) -> None:
    _, _, mine = await seed_agent(db, name="분류 담당", system_prompt="SECRET-PROMPT-TEXT")
    _, _, archived = await seed_agent(db, name="보관된 담당")
    archived.archived_at = datetime.now(UTC).replace(tzinfo=None)
    _, _, hidden = await seed_agent(db, name="숨은 담당", runtime_profile="skill_builder")
    _, _, theirs = await seed_agent(db, user_id=uuid.uuid4(), name="남의 담당")
    await db.commit()
    workflow = await _create(client)
    model.append(FakeModel({"kind": "question", "message": "어떤 문서를 다루나요?"}))

    history = [("user", "흐름 하나 만들어 줘"), ("assistant", "어떤 일을 하나요?")]
    answer = await _assist(db, workflow, "문서 처리", history=history)
    assert (answer.kind, answer.message) == ("question", "어떤 문서를 다루나요?")
    assert answer.plan == answer.issues == [] and answer.definition is None
    (messages,) = model[0].seen
    assert [type(m).__name__ for m in messages] == [
        "SystemMessage",
        "HumanMessage",
        "AIMessage",
        "HumanMessage",
    ]
    payload = json.loads(messages[-1].content)
    assert set(payload) == {"draft", "agents", "request"}
    assert payload["agents"] == [
        {"id": str(mine.id), "name": "분류 담당", "description": mine.description or ""}
    ]
    shown = json.dumps([m.content for m in messages], ensure_ascii=False)
    assert "SECRET-PROMPT-TEXT" not in shown
    for other in (archived, hidden, theirs):
        assert str(other.id) not in shown


@pytest.mark.asyncio
async def test_an_edit_that_does_not_apply_goes_back_twice_then_fails(
    client: AsyncClient, db: AsyncSession, model: list[FakeModel]
) -> None:
    await seed_agent(db)
    _, _, theirs = await seed_agent(db, user_id=uuid.uuid4())
    await db.commit()
    workflow = await _create(client)
    model.append(FakeModel(*(build(str(theirs.id)) for _ in range(ai_edit.REPAIRS + 1))))

    proposal = await _assist(db, workflow, "분류 흐름")
    assert (proposal.kind, proposal.definition) == ("failed", None)
    assert len(model[0].seen) == ai_edit.REPAIRS + 1
    first, second = model[0].seen[:2]
    note = second[-1]
    assert isinstance(note, ToolMessage) and note.tool_call_id == "call-1"
    assert f"agent_id {theirs.id} is not an offered agent" in note.content
    assert second[: len(first)] == first


@pytest.mark.asyncio
async def test_a_reply_that_is_not_the_tool_shape_is_retried(
    client: AsyncClient, db: AsyncSession, model: list[FakeModel]
) -> None:
    _, _, agent = await seed_agent(db)
    await db.commit()
    workflow = await _create(client)
    model.append(
        FakeModel({"kind": "edit", "commands": [{"op": "teleport"}]}, build(str(agent.id)))
    )

    proposal = await _assist(db, workflow, "분류 흐름")
    assert proposal.kind == "proposal"
    assert "message" in model[0].seen[1][-1].content


@pytest.mark.asyncio
async def test_an_edit_cut_at_the_output_limit_is_never_proposed(
    client: AsyncClient, db: AsyncSession, model: list[FakeModel]
) -> None:
    _, _, agent = await seed_agent(db)
    await db.commit()
    workflow = await _create(client)
    whole = build(str(agent.id))
    cut = Cut(whole, commands=whole["commands"][:1])

    model.append(FakeModel(cut, whole))
    proposal = await _assist(db, workflow, "문의를 분류해서 결과로 내보내 줘")
    assert proposal.kind == "proposal" and proposal.definition is not None
    assert [n["id"] for n in proposal.definition["nodes"]] == ["start", "classify", "done"]
    first, second = model[0].seen
    assert second[:-1] == first and "output limit" in second[-1].content

    question = Cut(kind="question", message="어떤 에이전트를 쓸까요? 후보는")
    model[0] = FakeModel(cut, question, cut)
    proposal = await _assist(db, workflow, "문의를 분류해서 결과로 내보내 줘")
    assert (proposal.kind, proposal.definition) == ("failed", None)
    assert "길어서" in proposal.message
    assert (proposal.tokens_in, proposal.tokens_out) == (300, 60)


@pytest.mark.asyncio
async def test_checks_still_apply_to_a_proposal_that_keeps_an_issue(
    client: AsyncClient, db: AsyncSession, model: list[FakeModel]
) -> None:
    """A graph the checks reject is sent back (``REPAIRS`` times); if it stays, the issues are
    reported and the accepted draft still cannot be published."""
    _, _, agent = await seed_agent(db)
    await db.commit()
    workflow = await _create(client)
    dangling = build(str(agent.id))
    dangling["commands"] = dangling["commands"][:-1]
    model.append(FakeModel(*(dangling for _ in range(ai_edit.REPAIRS + 1))))

    proposal = await _assist(db, workflow, "분류 흐름")
    assert proposal.kind == "proposal"
    assert len(model[0].seen) == ai_edit.REPAIRS + 1
    assert "check " in model[0].seen[1][-1].content
    assert proposal.issues and all(issue.code for issue in proposal.issues)

    saved = await client.put(
        f"{BASE}/{workflow['id']}/draft",
        json={"revision": 1, "definition": proposal.definition},
    )
    publish = await client.post(
        f"{BASE}/{workflow['id']}/publish", json={"revision": saved.json()["draft_revision"]}
    )
    assert publish.status_code == 422


@pytest.mark.asyncio
async def test_a_stale_revision_or_a_missing_system_model_is_a_409(
    client: AsyncClient, db: AsyncSession, model: list[FakeModel], monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_agent(db)
    await db.commit()
    workflow = await _create(client)
    binding = await client.put(f"{BASE}/{workflow['id']}/assist/conversation")
    assert binding.status_code == 200, binding.text
    cid = binding.json()["conversation_id"]
    url = f"/api/conversations/{cid}/ag-ui/runs"

    def command(revision: int) -> dict[str, Any]:
        return ag_ui_run_input(cid, forwardedProps={"moldy": {"workflowRevision": revision}})

    stale = await client.post(url, json=command(7))
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "WORKFLOW_DRAFT_STALE")

    async def missing(*_args: Any, **_kwargs: Any) -> Any:
        raise SystemModelNotConfiguredError("text_primary")

    monkeypatch.setattr("app.services.workflow_editor_conversation.resolve_system_model", missing)
    response = await client.post(url, json=command(workflow["draft_revision"]))
    assert (response.status_code, response.json()["error"]["code"]) == (
        409,
        "SYSTEM_LLM_NOT_CONFIGURED",
    )


def _q3(agent_id: str) -> WorkflowDefinition:
    return WorkflowDefinition.model_validate(inquiry_workflow(agent_id))


def test_commands_apply_in_order_and_name_what_failed() -> None:
    agent = str(uuid.uuid4())
    base = _q3(agent)
    result, problems = apply_commands(
        base,
        [
            RemoveNode(op="remove_node", node_id="review"),
            Connect.model_validate(
                {"op": "connect", "from": "is_urgent", "to": "draft", "when": "true"}
            ),
            UpdateNode.model_validate(
                {
                    "op": "update_node",
                    "node": {"id": "fail", "type": "fail", "label": "끝", "reason": "x"},
                }
            ),
            SetInputs(op="set_inputs", inputs=[]),
        ],
        {agent},
    )
    assert problems == []
    assert result is not None
    assert "review" not in {node.id for node in result.nodes}
    assert all("review" not in (edge.from_, edge.to) for edge in result.edges)
    assert result.inputs == []
    assert "review" in {node.id for node in base.nodes}


@pytest.mark.parametrize(
    ("command", "problem"),
    [
        (RemoveNode(op="remove_node", node_id="start"), "the start node cannot be removed"),
        (
            AddNode.model_validate({"op": "add_node", "node": {"id": "fail", "type": "fail"}}),
            "node id 'fail' is already used",
        ),
        (
            AddNode.model_validate({"op": "add_node", "node": {"id": "other", "type": "start"}}),
            "the draft already has its start node",
        ),
        (
            UpdateNode.model_validate(
                {"op": "update_node", "node": {"id": "start", "type": "fail"}}
            ),
            "the start node keeps its kind",
        ),
        (
            Connect.model_validate({"op": "connect", "from": "start", "to": "ghost"}),
            "no node 'ghost'",
        ),
    ],
)
def test_commands_that_cannot_apply_are_refused(command: Any, problem: str) -> None:
    agent = str(uuid.uuid4())
    result, problems = apply_commands(_q3(agent), [command], {agent})
    assert result is None
    assert problems == [f"command 1 ({command.op}): {problem}"]


def test_removing_what_is_absent_changes_nothing() -> None:
    """The end state is the same (a model sometimes "clears" an empty draft first)."""
    agent = str(uuid.uuid4())
    base = _q3(agent)
    absent = [
        RemoveNode(op="remove_node", node_id="nope"),
        ai_edit.Disconnect.model_validate({"op": "disconnect", "from": "start", "to": "done"}),
    ]
    result, problems = apply_commands(base, absent, {agent})
    assert problems == [] and result is not None and result.dump() == base.dump()


def test_a_connect_before_its_add_node_still_applies() -> None:
    base = WorkflowDefinition.model_validate(empty_definition())
    commands = [
        Connect.model_validate({"op": "connect", "from": "start", "to": "done"}),
        AddNode.model_validate(
            {"op": "add_node", "node": {"id": "done", "type": "output", "fields": {}}}
        ),
    ]
    result, problems = apply_commands(base, commands, set())
    assert problems == [] and result is not None
    assert [(edge.from_, edge.to) for edge in result.edges] == [("start", "done")]


@pytest.mark.asyncio
async def test_an_edit_that_changes_nothing_goes_back() -> None:
    """The message says what changes but the commands change nothing: repair, then fail."""
    agent = str(uuid.uuid4())
    base = _q3(agent)
    seen: list[Any] = []

    async def model(messages: list[Any]) -> ai_edit.ModelTurn:
        seen.append(messages)
        args = {"kind": "edit", "message": "기한을 바꿨어요", "commands": []}
        return ai_edit.ModelTurn(args=args, raw=AIMessage(content=""), tool_call_id=None)

    proposal = await ai_edit.propose(
        base, [ai_edit.OfferedAgent(agent, "A", "")], "기한을 2시간으로", [], model=model
    )
    assert (proposal.kind, proposal.attempts) == ("failed", ai_edit.REPAIRS + 1)
    assert proposal.problems == [ai_edit.NO_CHANGE]
    assert ai_edit.NO_CHANGE in str(seen[1][-1].content)


def test_a_name_error_comes_back_with_the_naming_rule() -> None:
    turn = ai_edit.ModelTurn(args={}, raw=AIMessage(content=""), tool_call_id=None)
    repaired = ai_edit._repair_messages(
        turn, ["fields.최종글.[key]: String should match pattern '^[A-Za-z_][A-Za-z0-9_]{0,63}$'"]
    )
    assert ai_edit.NAME_HINT in str(repaired[-1].content)
    missing = ai_edit._repair_messages(turn, ["command 3 (connect): no node 'write_reply'"])
    assert ai_edit.MISSING_HINT in str(missing[-1].content)


def test_a_result_that_breaks_the_schema_is_reported() -> None:
    base = WorkflowDefinition.model_validate(empty_definition())
    result, problems = apply_commands(
        base,
        [SetInputs.model_validate({"op": "set_inputs", "inputs": [{"name": "a"}, {"name": "a"}]})],
        set(),
    )
    assert result is None
    assert problems and problems[0].startswith("result: ")


def test_arguments_nested_under_one_unknown_key_are_unwrapped_once() -> None:
    """Claude through the gateway sometimes nests the whole call under one parameter name."""
    reply = {"kind": "question", "message": "무엇을 할까요?"}
    assert ai_edit.unwrapped({"$PARAMETER_NAME": reply}) == reply
    assert ai_edit.unwrapped(reply) == reply
    assert ai_edit.unwrapped({"kind": {"nested": True}}) == {"kind": {"nested": True}}
    assert ai_edit.unwrapped({"x": "text"}) == {"x": "text"}
    assert ai_edit.unwrapped(None) == {}
