"""A conversation whose agent uses a tool or MCP server someone else owns.

Where organization permissions are enforced, a shared tool (or one's own tool after its
ownership moved) does not close the conversation: it opens with that owner's key hidden,
also once the permission is gone, while the run no longer gets the tool. A key of someone
else that cannot be checked keeps the conversation closed and says so. Where permissions
are not enforced, a tool of someone else closes the conversation as before.
"""

from __future__ import annotations

from base64 import b64encode
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.tool_factory import create_tool_for_runtime
from app.authz import runtime
from app.config import settings
from app.credentials import tenant_encryption
from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.agent_lifecycle import ConversationRunAgent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink
from app.models.tool import AgentToolLink, Tool
from app.services import readiness_cache
from app.services.chat_service import prepare_executable_conversation
from app.services.conversation_agent_context import resolve_agent_context
from app.tenancy.checkpoint_audit import run_configurable
from app.tools.domain import ToolRunContext
from app.tools.registry import registry
from tests import test_tool_connection_wait_start_p11 as web
from tests.authz.d04_support import add_server, add_tool
from tests.authz.e01_support import add_agent, base, seed
from tests.authz.f05_support import CALLER, OWNER, secret
from tests.authz.g01_support import enforce, runnable
from tests.authz.unit_scope_fixture import unit_context
from tests.integration._seed import seed_conversation_with_agent
from tests.login_fixture import fixture_access
from tests.test_ag_ui_fork_checkpoints import conversation_graph
from tests.test_tool_connection_wait_start_p11 import flags, short_streams, woken  # noqa: F401
from tests.tool_gateway.dispatch_policy import allow_registered_call

pytestmark = pytest.mark.asyncio

ME, OWNER_SUBJECT = f"user:{CALLER}", f"user:{OWNER}"
KEY = "made-up-lent-key-5b1e"
NEXT_KEY = "made-up-next-owner-key-90d3"
TYPED_KEY = "made-up-typed-key-c418"
VIEWS = {
    "snapshot": "/ag-ui/snapshot",
    "messages": "/messages",
    "export": "/messages?view=export",
    "traces": "/traces",
}
Where = Literal["root", "own_child", "other_child"]
Triple = tuple[str, str, str]


@dataclass
class Opened:
    conversation_id: UUID
    agent: Agent
    row: Tool | McpServer
    credential: Credential
    run_grants: set[Triple]
    use_grants: set[Triple]


@pytest.fixture
def saver(monkeypatch: pytest.MonkeyPatch) -> InMemorySaver:
    kept = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: kept)

    async def child_llm(*_a: object, **_k: object) -> str:
        return "test-fixture"

    monkeypatch.setattr("app.agent_runtime.subagents.resolve_llm_api_key_for_agent", child_llm)
    return kept


async def _remember(saver: InMemorySaver, conversation: Conversation, said: str = KEY) -> None:
    config = {
        "configurable": run_configurable(str(conversation.id), uuid4(), conversation.tenant_id)
    }
    call = {"id": "call-1", "name": "lookup", "args": {"note": f"sent {said}"}}
    await conversation_graph(saver).ainvoke(
        {
            "messages": [
                HumanMessage("look it up", id="user-1"),
                AIMessage(f"calling with {said}", id="assistant-1", tool_calls=[call]),
                ToolMessage(f"echo {said}", tool_call_id="call-1", id="tool-1"),
            ]
        },
        config,
        durability="sync",
    )


async def _link(
    db: AsyncSession, agent: Agent, kind: str, *, owner: UUID, required: bool
) -> tuple[Tool | McpServer, Credential, tuple[str, str]]:
    credential = await secret(db, owner, KEY)
    if kind == "tool":
        row: Tool | McpServer = await add_tool(db, owner=owner)
        db.add(AgentToolLink(agent_id=agent.id, tool_id=row.id, required=required))
        use = ("can_use", f"tool:{row.id}")
    else:
        row, mcp_tool = await add_server(db, owner=owner)
        db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp_tool.id, required=required))
        use = ("can_invoke", f"mcp_tool:{mcp_tool.id}")
    row.credential_id, row.credential_mode = credential.id, "shared"
    await db.commit()
    return row, credential, use


async def _open(
    db: AsyncSession,
    saver: InMemorySaver,
    *,
    kind: str = "tool",
    where: Where = "root",
    root: Literal["mine", "shared"] = "mine",
    owner: UUID = OWNER,
    required: bool = False,
) -> Opened:
    """The caller's conversation; ``where`` is the agent that links ``owner``'s tool."""
    conversation_id = await seed_conversation_with_agent()
    conversation = await db.get_one(Conversation, conversation_id)
    parent = await db.get_one(Agent, conversation.agent_id)
    await seed(db)
    if root == "shared":
        parent.user_id, parent.identity_mode = OWNER, "per_user"
        await db.commit()
    await secret(db, CALLER, "made-up-model-key", "openai")
    grants = {*runnable(parent, account=CALLER), (ME, "can_view_config", f"agent:{parent.id}")}
    target = parent
    if where != "root":
        target = await add_agent(db, owner=CALLER if where == "own_child" else OWNER)
        db.add(AgentSubAgentLink(parent_agent_id=parent.id, sub_agent_id=target.id))
        await db.commit()
        for who in (ME, OWNER_SUBJECT, f"agent:{parent.id}"):
            grants.add((who, "can_run", f"agent:{target.id}"))
            grants.add((who, "can_use", f"llm_model:{target.model_id}"))
    row, credential, use = await _link(db, target, kind, owner=owner, required=required)
    subjects = (ME, OWNER_SUBJECT, f"agent:{parent.id}", f"agent:{target.id}")
    await _remember(saver, conversation)
    return Opened(
        conversation_id, target, row, credential, grants, {(who, *use) for who in subjects}
    )


def _permit(monkeypatch: pytest.MonkeyPatch, *grants: Triple) -> None:
    enforce(monkeypatch, *grants)
    readiness_cache.invalidate_all()


async def _views(client: AsyncClient, conversation_id: UUID) -> dict[str, Any]:
    client.cookies.set(settings.cookie_name_access, await fixture_access(CALLER))
    return {
        name: await client.get(f"/api/conversations/{conversation_id}{path}")
        for name, path in VIEWS.items()
    }


async def _assert_opens_masked(client: AsyncClient, conversation_id: UUID, *hidden: str) -> None:
    for name, answer in (await _views(client, conversation_id)).items():
        assert answer.status_code == 200, (name, answer.text)
        for key in hidden or (KEY,):
            assert key not in answer.text, name
        if name != "traces":
            assert "<redacted>" in answer.text, name


async def _remember_instead(
    db: AsyncSession, saver: InMemorySaver, conversation_id: UUID, said: str
) -> None:
    saver.storage.clear()
    await _remember(saver, await db.get_one(Conversation, conversation_id), said)


async def _send(client: AsyncClient, conversation_id: UUID) -> Any:
    return await web._post(client, conversation_id, web._body(conversation_id), accept=web.RECEIPT)


async def _run_tools(db: AsyncSession, conversation_id: UUID) -> list[dict[str, Any]]:
    me = CurrentUser(id=CALLER, email="me@test.com", name="Me")
    await prepare_executable_conversation(db, conversation_id, unit_context(CALLER))
    config = await resolve_agent_context(db, conversation_id, me, context=unit_context(CALLER))
    return list(config.tools_config)


@pytest.mark.parametrize("root", ["mine", "shared"])
@pytest.mark.parametrize("where", ["root", "own_child", "other_child"])
@pytest.mark.parametrize("kind", ["tool", "mcp"])
async def test_a_permitted_shared_tool_keeps_the_conversation_open_with_its_key_hidden(
    client: AsyncClient,
    db: AsyncSession,
    saver: InMemorySaver,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    where: Where,
    root: Literal["mine", "shared"],
) -> None:
    opened = await _open(db, saver, kind=kind, where=where, root=root)
    _permit(monkeypatch, *opened.run_grants, *opened.use_grants)

    await _assert_opens_masked(client, opened.conversation_id)
    sent = await _send(client, opened.conversation_id)
    assert sent.status_code == 200, sent.text


@pytest.mark.parametrize("kind", ["tool", "mcp"])
async def test_a_lent_key_its_owner_must_reconnect_stays_hidden_and_closes_nothing(
    client: AsyncClient,
    db: AsyncSession,
    saver: InMemorySaver,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    opened = await _open(db, saver, kind=kind)
    _permit(monkeypatch, *opened.run_grants, *opened.use_grants)
    opened.credential.status = "auth_needed"
    await db.commit()

    await _assert_opens_masked(client, opened.conversation_id)


@pytest.mark.parametrize("kind", ["tool", "mcp"])
async def test_a_share_link_of_the_conversation_hides_the_lent_key(
    client: AsyncClient,
    db: AsyncSession,
    saver: InMemorySaver,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    opened = await _open(db, saver, kind=kind)
    _permit(monkeypatch, *opened.run_grants, *opened.use_grants)
    created = await client.post(f"/api/conversations/{opened.conversation_id}/share")
    assert created.status_code in (200, 201), created.text

    shown = await client.get(f"/api/shares/{created.json()['share_token']}/messages")

    assert shown.status_code == 200, shown.text
    assert KEY not in shown.text
    assert "<redacted>" in shown.text


@pytest.mark.parametrize("kind", ["tool", "mcp"])
async def test_a_key_typed_into_a_lent_tool_and_a_login_sent_with_it_stay_hidden(
    client: AsyncClient,
    db: AsyncSession,
    saver: InMemorySaver,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    opened = await _open(db, saver, kind=kind, where="other_child")
    _permit(monkeypatch, *opened.run_grants, *opened.use_grants)
    login = {"username": "reports", "password": KEY}
    await tenant_encryption.seal(opened.credential, login, db=db)
    opened.credential.definition_key = "http_basic"
    if isinstance(opened.row, Tool):
        opened.row.parameters = {"url": "https://lookup.test", "headers": {"X-Api-Key": TYPED_KEY}}
    else:
        opened.row.url = f"https://lookup.test/mcp?api_key={TYPED_KEY}"
    await db.commit()
    pair = b64encode(f"reports:{KEY}".encode()).decode()
    await _remember_instead(db, saver, opened.conversation_id, f"{TYPED_KEY} and {pair}")

    await _assert_opens_masked(client, opened.conversation_id, KEY, TYPED_KEY, pair)


@pytest.mark.parametrize(
    ("where", "shown", "status"),
    [("own_child", False, 200), ("other_child", True, 200), ("other_child", False, 403)],
)
@pytest.mark.parametrize("unlinked", [False, True])
async def test_debug_traces_open_only_with_the_settings_of_a_lent_subagent(
    client: AsyncClient,
    db: AsyncSession,
    saver: InMemorySaver,
    monkeypatch: pytest.MonkeyPatch,
    where: Where,
    shown: bool,
    status: int,
    unlinked: bool,
) -> None:
    opened = await _open(db, saver, where=where)
    await _ran_with(db, opened)
    if unlinked:
        await db.execute(
            delete(AgentSubAgentLink).where(AgentSubAgentLink.sub_agent_id == opened.agent.id)
        )
        await db.commit()
    child = f"agent:{opened.agent.id}"
    settings_of_child = {(ME, "can_view_config", child)} if shown else set()
    _permit(monkeypatch, *opened.run_grants, *opened.use_grants, *settings_of_child)
    client.cookies.set(settings.cookie_name_access, await fixture_access(CALLER))

    traces = await client.get(f"/api/conversations/{opened.conversation_id}/debug/traces")

    assert traces.status_code == status, traces.text
    if not unlinked:
        await _assert_opens_masked(client, opened.conversation_id)


async def _ran_with(db: AsyncSession, opened: Opened) -> None:
    """An answer of the conversation the subagent took part in."""
    conversation = await db.get_one(Conversation, opened.conversation_id)
    run = ConversationRun(
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        user_id=CALLER,
        tenant_id=conversation.tenant_id,
        org_id=conversation.org_id,
        status="completed",
        source="chat",
        runtime_policy_version=1,
    )
    db.add(run)
    await db.flush()
    db.add(
        ConversationRunAgent(
            run_id=run.id,
            agent_id=opened.agent.id,
            agent_id_snapshot=opened.agent.id,
            role="subagent",
            path=[str(conversation.agent_id), str(opened.agent.id)],
            invoker_type="subagent",
            resource_owner_user_id=opened.agent.user_id,
        )
    )
    await db.commit()


async def test_ordinary_words_in_ones_own_tool_settings_stay_readable(
    client: AsyncClient,
    db: AsyncSession,
    saver: InMemorySaver,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened = await _open(db, saver, owner=CALLER)
    monkeypatch.setattr(runtime, "_current", runtime.legacy_service())
    assert isinstance(opened.row, Tool)
    opened.row.parameters = {"params": {"session": "default-view"}}
    await db.commit()
    await _remember_instead(db, saver, opened.conversation_id, f"default-view with {KEY}")

    await _assert_opens_masked(client, opened.conversation_id)
    assert "default-view with" in (await _views(client, opened.conversation_id))["messages"].text


@pytest.mark.parametrize("where", ["root", "own_child", "other_child"])
@pytest.mark.parametrize("kind", ["tool", "mcp"])
async def test_without_permission_the_past_opens_masked_and_the_run_has_no_tool(
    client: AsyncClient,
    db: AsyncSession,
    saver: InMemorySaver,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    where: Where,
) -> None:
    """Never granted and revoked look the same to a run: no permission when it starts."""
    opened = await _open(db, saver, kind=kind, where=where)
    _permit(monkeypatch, *opened.run_grants, *opened.use_grants)
    if where == "root":
        assert len(await _run_tools(db, opened.conversation_id)) == 1

    _permit(monkeypatch, *opened.run_grants)

    await _assert_opens_masked(client, opened.conversation_id)
    if where == "root":
        assert await _run_tools(db, opened.conversation_id) == []
    sent = await _send(client, opened.conversation_id)
    assert sent.status_code == 200, sent.text


@pytest.mark.parametrize("kind", ["tool", "mcp"])
async def test_a_required_tool_without_permission_refuses_the_question_not_the_past(
    client: AsyncClient,
    db: AsyncSession,
    saver: InMemorySaver,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    opened = await _open(db, saver, kind=kind, required=True)
    _permit(monkeypatch, *opened.run_grants)

    sent = await _send(client, opened.conversation_id)

    assert sent.status_code == 409, sent.text
    assert sent.json()["error"]["code"] == "agent_not_ready"
    await web._nothing_kept(db, opened.conversation_id)
    await _assert_opens_masked(client, opened.conversation_id)


async def test_a_tool_whose_ownership_moved_keeps_the_conversation_open(
    client: AsyncClient,
    db: AsyncSession,
    saver: InMemorySaver,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tool moves without its former owner's key; the new owner connects theirs."""
    opened = await _open(db, saver, owner=CALLER)
    govern = (ME, "can_govern", f"tool:{opened.row.id}")
    _permit(monkeypatch, *opened.run_grants, *opened.use_grants, govern)
    await _assert_opens_masked(client, opened.conversation_id)
    opened.row.credential_id = None
    await db.commit()

    moved = await client.post(
        f"{base('tool', opened.row.id)}/transfer",
        json={"new_owner_id": str(OWNER), "keep_manager": True},
    )

    assert moved.status_code == 200, moved.text
    await db.refresh(opened.row)
    assert opened.row.user_id == OWNER
    opened.row.credential_id = (await secret(db, OWNER, NEXT_KEY)).id
    await db.commit()
    await _remember_instead(db, saver, opened.conversation_id, NEXT_KEY)
    await _assert_opens_masked(client, opened.conversation_id, NEXT_KEY)
    sent = await _send(client, opened.conversation_id)
    assert sent.status_code == 200, sent.text


@pytest.mark.parametrize("root", ["mine", "shared"])
@pytest.mark.parametrize("where", ["root", "other_child"])
@pytest.mark.parametrize("kind", ["tool", "mcp"])
async def test_a_lent_key_that_cannot_be_checked_closes_the_conversation_and_says_why(
    client: AsyncClient,
    db: AsyncSession,
    saver: InMemorySaver,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    where: Where,
    root: Literal["mine", "shared"],
) -> None:
    opened = await _open(db, saver, kind=kind, where=where, root=root)
    _permit(monkeypatch, *opened.run_grants, *opened.use_grants)
    opened.credential.data_encrypted = "cannot-be-opened"
    await db.commit()

    answers = await _views(client, opened.conversation_id)
    answers["send"] = await _send(client, opened.conversation_id)

    for name, answer in answers.items():
        assert answer.status_code == 503, (name, answer.text)
        error = answer.json()["error"]
        assert error["code"] == "CONVERSATION_KEYS_UNAVAILABLE", name
        assert "도구의 소유자" in error["message"]
        assert KEY not in answer.text
    await web._nothing_kept(db, opened.conversation_id)


async def test_ones_own_key_that_cannot_be_opened_does_not_close_the_conversation(
    client: AsyncClient,
    db: AsyncSession,
    saver: InMemorySaver,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened = await _open(db, saver, owner=CALLER)
    _permit(monkeypatch, *opened.run_grants, *opened.use_grants)
    opened.credential.data_encrypted = "cannot-be-opened"
    await db.commit()

    for name, answer in (await _views(client, opened.conversation_id)).items():
        assert answer.status_code == 200, (name, answer.text)


@pytest.mark.parametrize("where", ["root", "own_child", "other_child"])
async def test_where_permissions_are_not_enforced_someone_elses_tool_stays_refused(
    client: AsyncClient,
    db: AsyncSession,
    saver: InMemorySaver,
    monkeypatch: pytest.MonkeyPatch,
    where: Where,
) -> None:
    opened = await _open(db, saver, where=where)
    monkeypatch.setattr(runtime, "_current", runtime.legacy_service())

    answers = await _views(client, opened.conversation_id)
    answers["send"] = await _send(client, opened.conversation_id)

    for name, answer in answers.items():
        assert answer.status_code == 404, (name, answer.text)
        assert KEY not in answer.text
    await web._nothing_kept(db, opened.conversation_id)


async def test_where_permissions_are_not_enforced_a_switched_off_tool_closes_nothing(
    client: AsyncClient,
    db: AsyncSession,
    saver: InMemorySaver,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened = await _open(db, saver)
    monkeypatch.setattr(runtime, "_current", runtime.legacy_service())
    assert isinstance(opened.row, Tool)
    opened.row.enabled = False
    await db.commit()
    await _assert_opens_masked(client, opened.conversation_id)
    opened.credential.data_encrypted = "cannot-be-opened"
    await db.commit()

    for name, answer in (await _views(client, opened.conversation_id)).items():
        assert answer.status_code == 200, (name, answer.text)


@pytest.mark.parametrize("change", ["detached", "key_replaced"])
async def test_an_answer_kept_while_the_key_was_lent_stays_without_it(
    client: AsyncClient,
    db: AsyncSession,
    saver: InMemorySaver,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """Once the tool is detached or its key replaced, no reader knows the lent key; the
    result was kept without it."""
    opened = await _open(db, saver)
    _permit(monkeypatch, *opened.run_grants, *opened.use_grants)
    assert isinstance(opened.row, Tool)
    opened.row.parameters = {"method": "GET", "url": "https://lookup.example.test"}
    await allow_registered_call(db, opened.row)

    async def echo(ctx: ToolRunContext) -> dict[str, Any]:
        assert ctx.credentials is not None
        return {"http_status": 200, "body": {"sent": f"Bearer {ctx.credentials['token']}"}}

    monkeypatch.setattr(registry.require("http_request"), "runner", echo)
    [config] = await _run_tools(db, opened.conversation_id)
    tool = create_tool_for_runtime(config)
    assert tool is not None
    call = {"type": "tool_call", "id": "call-1", "name": tool.name, "args": {}}
    answer = await tool.ainvoke(call)
    assert answer.status == "success", answer.content
    assert "Bearer <redacted>" in str(answer.content)

    conversation = await db.get_one(Conversation, opened.conversation_id)
    saver.storage.clear()
    graph = conversation_graph(saver)
    configurable = run_configurable(str(conversation.id), uuid4(), conversation.tenant_id)
    asked = AIMessage("", id="assistant-1", tool_calls=[call])
    await graph.ainvoke(
        {"messages": [HumanMessage("look", id="user-1"), asked, answer]},
        {"configurable": configurable},
        durability="sync",
    )
    if change == "detached":
        await db.execute(delete(AgentToolLink).where(AgentToolLink.agent_id == opened.agent.id))
    else:
        opened.row.credential_id = (await secret(db, OWNER, "made-up-next-key")).id
    await db.commit()

    for name, shown in (await _views(client, opened.conversation_id)).items():
        assert shown.status_code == 200, (name, shown.text)
        assert KEY not in shown.text, name
