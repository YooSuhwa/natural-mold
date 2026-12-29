"""Every run of the main chat sends the same tools and questions, and refuses what it cannot do."""

from dataclasses import dataclass, replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from deepagents.graph import DeepAgentState
from httpx import AsyncClient
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.moldy_access import READ_RULE
from app.agent_runtime.moldy_budget import prepare
from app.agent_runtime.moldy_draft_tool import tool as draft_tool
from app.agent_runtime.moldy_platform import ReadRequest, proposal_tool
from app.agent_runtime.moldy_platform import tool as platform_tool
from app.agent_runtime.recovery_tool_middleware import RecoveryToolMiddleware
from app.chat_recovery.fence import RunFence, claim_run_owner, fence_for_run, run_fence_scope
from app.exceptions import AppError
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.schemas.chat_resource_context import ChatResourceContextRequest
from app.schemas.moldy import MainContext
from app.schemas.moldy_selection import ComposerRefs
from app.services import moldy_access_run
from app.services.ag_ui_deferred_delivery import _prepare
from app.services.ag_ui_fork_branch import adopt_fork_branch
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.chat_resource_context import ChatResourceContextResolver
from app.services.chat_resource_context_payload import apply_frozen_resource_context
from app.services.chat_resource_context_sources import ResourceContextScope
from app.services.conversation_run_state import transition_run
from app.services.moldy_context import pin_main_read
from app.services.moldy_platform import authorized_source, read
from app.services.moldy_selections import bind
from app.skills.execution import execution_plans
from app.skills.intake import evidence
from app.tenancy.checkpoint_audit import run_configurable
from tests.agent_runtime.test_moldy_budget import prompt
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_ag_ui_command_http import _body, _endpoint
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_ag_ui_fork_branch import ForkGraphInput, ask_fork
from tests.test_chat_recovery_tool_receipts import CALL_ID, builtin
from tests.test_chat_recovery_tool_receipts import request as call
from tests.test_moldy_access import accounts as accounts
from tests.test_moldy_access import apply, command, fresh
from tests.test_moldy_links import URL, decide, install_memo
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import HOME
from tests.test_moldy_sessions import configured as configured

CTX = unit_context(TEST_USER_ID)


@dataclass
class Main:
    db: AsyncSession
    client: AsyncClient
    main: dict
    parent: ConversationRun
    skill: str
    item: dict
    check: AsyncMock
    position: int = 1

    async def link(self) -> None:
        body = {
            "conversation_id": str(self.parent.conversation_id),
            "main": self.main,
            "kind": "skill",
            "request_id": str(uuid4()),
            "revision": self.item["revision"],
            "target_id": self.skill,
            "operation": "review",
        }
        linked = await self.client.post(URL, json=await decide(self.client, body))
        assert linked.status_code == 200, linked.text

    async def ask(self, content: str, *, chosen=False, referred=False) -> tuple[str, RunFence]:
        """Start the next question of this chat and return its message id and owner."""
        db, cid, agent = self.db, self.parent.conversation_id, self.parent.agent_id
        assert agent
        payload: dict = {"messages": [{"role": "user", "content": content}]}
        if referred:
            scope = ResourceContextScope(CTX, agent, cid)
            frozen = await ChatResourceContextResolver(db, scope).resolve(
                ChatResourceContextRequest.model_validate(
                    {"resources": [{"kind": "skill", "id": self.skill, "label": "memo"}]}
                )
            )
            payload = apply_frozen_resource_context(payload, frozen)
        self.position += 1
        queued = ConversationRunInput(
            conversation_id=cid,
            agent_id=agent,
            user_id=CTX.user_id,
            client_request_id=str(uuid4()),
            source="chat",
            status="pending",
            position=self.position,
            input_payload=payload,
            attachment_ids=[],
        )
        db.add(queued)
        await db.flush()
        if chosen:
            command, rest = content.split(" ", 1)
            refs = {
                "version": 1,
                "bindings": [
                    {
                        "kind": "skill",
                        "id": self.skill,
                        "revision": self.item["revision"],
                        "key": "x",
                    }
                ],
                "segments": [{"ref": "x", "display": command}, {"text": " " + rest}],
            }
            await bind(
                db,
                CTX,
                queued,
                MainContext.model_validate(self.main),
                ComposerRefs.model_validate(refs),
                None,
            )
        await db.commit()
        accepted = await admit_chat_execution(
            db,
            OwnedExecutionRequest(
                conversation_id=cid,
                root_agent_id=agent,
                context=CTX,
                source="chat",
                input_preview=None,
                run_metadata={"queue_input_id": str(queued.id)},
            ),
        )
        run = await db.get_one(ConversationRun, accepted.run_id)
        await transition_run(db, run, "running", worker_instance_id="same-requests")
        queued.run_id, queued.status = run.id, "claimed"
        fence = claim_run_owner(run, "same-requests")
        await db.commit()
        return str(queued.id), replace(fence, contract_version=1, main_tool_owner=agent)

    async def finish(self, fence: RunFence) -> None:
        await transition_run(
            self.db, await self.db.get_one(ConversationRun, fence.run_id), "completed"
        )
        await self.db.commit()


@pytest.fixture
async def chat(db, client, main_run, monkeypatch, tmp_path) -> Main:
    skill, item = await install_memo(db, client, monkeypatch, tmp_path)
    parent = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    actor = SimpleNamespace(actor_agent_id=parent.agent_id, participant_id=uuid4())
    monkeypatch.setattr(execution_plans, "authorize", AsyncMock(return_value=(actor, None, 1)))
    check = AsyncMock(return_value=SimpleNamespace(allowed=True))
    monkeypatch.setattr(evidence, "check_skill_access", check)
    return Main(db, client, main_run["main"], parent, skill, item, check)


async def sent(fence: RunFence, *messages) -> list:
    with run_fence_scope(fence):
        return (await prepare(prompt(list(messages)))).messages


@dataclass
class Branches:
    """Run edits and new answers of the chat through the public command and a real graph."""

    chat: Main
    graph: CompiledStateGraph
    saver: InMemorySaver
    started: AsyncMock
    base: str = ""

    async def answer(self, run_id: UUID, messages, base: str | None = None) -> None:
        where = run_configurable(str(self.chat.parent.conversation_id), run_id, CTX.tenant_id)
        config: RunnableConfig = {
            "configurable": {**where, **({"checkpoint_id": base} if base else {})}
        }
        await self.graph.ainvoke({"messages": messages}, config, durability="sync")

    async def points(self) -> list[str]:
        thread = {"thread_id": str(self.chat.parent.conversation_id), "checkpoint_ns": ""}
        return [row.checkpoint["id"] async for row in self.saver.alist({"configurable": thread})]

    async def start(self, operation: str, base: str, head: str, messages: list):
        db, cid = self.chat.db, self.chat.parent.conversation_id
        home = (await self.chat.client.get(HOME)).json()
        names = ("main_conversation_id", "main_generation", "context_revision", "checkpoint_id")
        body = {
            **_body(cid),
            "runId": str(uuid4()),
            "messages": messages,
            "forwardedProps": {
                "moldy": {
                    "main": {name: home[name] for name in names},
                    "operation": operation,
                    "checkpointId": base,
                    "expectedHead": head,
                }
            },
        }
        accepted = await self.chat.client.post(_endpoint(cid), json=body)
        assert accepted.status_code == 200, accepted.text
        self.base = base
        assert self.started.await_args
        ready = await _prepare(db, self.started.await_args.args[0])
        assert ready and isinstance(ready.input_payload, dict)
        ready.run.execution_contract_version = 1
        await transition_run(db, ready.run, "running", worker_instance_id="same-requests")
        fence = claim_run_owner(ready.run, "same-requests")
        await db.commit()
        return ready.run, fence, ready.input_payload["messages"]

    async def settle(self, run: ConversationRun, messages) -> None:
        db = self.chat.db
        await self.answer(run.id, messages, self.base)
        conversation = await db.get_one(Conversation, run.conversation_id)
        await adopt_fork_branch(db, conversation, CTX, run)
        await transition_run(db, run, "completed")
        await db.commit()


@pytest.fixture
async def branches(chat, monkeypatch, detached_reader, concurrent_sqlite_sessions) -> Branches:
    saver, started = InMemorySaver(), AsyncMock()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    monkeypatch.setattr("app.services.ag_ui_deferred_delivery.dispatch_ag_ui_run", started)
    builder = StateGraph(DeepAgentState, input_schema=ForkGraphInput)
    builder.add_node("answer", ask_fork)
    builder.add_edge(START, "answer")
    builder.add_edge("answer", END)
    return Branches(chat, builder.compile(checkpointer=saver), saver, started)


@pytest.fixture
async def branch(request, chat, branches):
    """An edit or a new answer whose question had no chosen target."""
    first, fence = await chat.ask("안녕하세요")
    await branches.answer(fence.run_id, [HumanMessage(id=first, content="안녕하세요")])
    await chat.finish(fence)
    head, before_answer, *_, start = await branches.points()
    if request.param == "edit":
        message = {"role": "user", "id": "edited", "content": "반갑습니다"}
        return await branches.start("edit", start, head, [message])
    return await branches.start("regenerate", before_answer, head, [])


both = pytest.mark.parametrize("branch", ["edit", "regenerate"], indirect=True)


@both
async def test_a_branch_without_a_chosen_target_reads_but_cannot_propose_or_save(chat, branch):
    run, fence, history = branch
    assert fence.main_tool_owner == run.agent_id
    assert fence.main_access and not fence.main_proposals and fence.main_draft is None
    assert authorized_source(run)
    assert (await read(chat.db, run, ReadRequest(kind="skill")))["items"]
    assert await sent(fence, *history.value) == history.value

    guard, handler = RecoveryToolMiddleware(), AsyncMock()
    with run_fence_scope(fence):
        for tool, args in (
            (proposal_tool(AsyncMock()), {"kind": "work"}),
            (draft_tool(), {"text": "원문"}),
        ):
            answer = await guard.awrap_tool_call(call(tool, **args), handler)
            assert isinstance(answer, ToolMessage) and answer.status == "error"
        handler.assert_not_awaited()
        reads = platform_tool(AsyncMock())
        handler.return_value = ToolMessage("{}", name=reads.name, tool_call_id=CALL_ID)
        await guard.awrap_tool_call(call(reads, kind="skill"), handler)
        handler.assert_awaited_once()


@both
async def test_a_read_only_chat_keeps_its_limit_on_a_branch(accounts, chat, branch):
    _, fence, history = branch
    await apply(chat.client, command(await fresh(chat.client)))
    tools = [platform_tool(AsyncMock()), builtin("web_search"), draft_tool()]
    with run_fence_scope(fence):
        limited = await prepare(prompt(list(history.value)).override(tools=tools))
        handler = AsyncMock()
        answer = await RecoveryToolMiddleware().awrap_tool_call(
            call(builtin("web_search"), query="날씨"), handler
        )
    assert limited.tools == tools[:1]
    assert limited.system_message and READ_RULE in limited.system_message.text
    assert isinstance(answer, ToolMessage) and "ACCESS_READ_ONLY" in answer.content
    handler.assert_not_awaited()


@both
@pytest.mark.parametrize("stopped", ["before", "after"])
async def test_a_stopped_branch_resumes_with_the_tools_it_was_sent(chat, branch, stopped):
    run, _, _ = branch
    if stopped == "before":
        run.metadata_json = {moldy_access_run.KEY: run.metadata_json[moldy_access_run.KEY]}
        await chat.db.commit()
    resume = ConversationRun(
        source="resume",
        run_source="CHAT",
        conversation_id=run.conversation_id,
        parent_run_id=run.id,
        agent_id=run.agent_id,
        execution_contract_version=1,
    )
    await pin_main_read(chat.db, CTX, resume)
    kept = resume.metadata_json
    assert kept and run.metadata_json
    assert kept.get("moldy_main_tools_v1") is (None if stopped == "before" else True)
    assert "moldy_proposals_v1" not in kept
    assert kept[moldy_access_run.KEY] == run.metadata_json[moldy_access_run.KEY]
    assert moldy_access_run.draft_mode(resume) is None


@pytest.mark.parametrize("version", ["old", "new"])
async def test_a_result_notice_shows_the_main_view_only_when_it_was_accepted_with_one(
    accounts, chat, version
):
    await apply(chat.client, command(await fresh(chat.client)))
    _, fence = await chat.ask("작업 결과입니다")
    run = await chat.db.get_one(ConversationRun, fence.run_id)
    run.execution_contract_version = 1
    run.metadata_json = {"moldy_result_notice": str(uuid4()), "inbox_source": "subagent_result"}
    if version == "new":
        await pin_main_read(chat.db, CTX, run)
    await chat.db.commit()
    notice = fence_for_run(run)

    assert notice.main_tool_owner is None and notice.main_draft is None
    assert not notice.main_proposals
    with pytest.raises(AppError):
        await read(chat.db, run, ReadRequest(kind="skill"))
    assert (notice.main_view, notice.main_access) == (
        (run.agent_id, True) if version == "new" else (None, False)
    )
    question = HumanMessage(content="작업 결과입니다")
    with run_fence_scope(notice):
        shown = (await prepare(prompt([question]).override(tools=[draft_tool()]))).tools
    assert bool(shown) is (version == "old")
