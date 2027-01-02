"""What a connection card shows of a subagent's tool, and a start the answer reader refuses.

1-2's ``to_public`` and 1-A16: a viewer who may not see an agent's settings gets only the
name and reason of that agent's owner item. A parent and its subagent have their own
``can_view_config``; seeing the parent's settings does not show the subagent's resource
id, tool names or auth definition. Checked on the shared publishing step (web start
refusal, external Agent API), the wait receipt, the wait API and the snapshot.

A start whose answer the masked reader would refuse (a subagent's tool key that is not the
reader's and cannot be checked: ``collect_conversation_secret_values``) is refused before any
input or wait is saved; a start that is accepted leaves one input and one wait, also when
sent again with the same run id and for the caller's own parent.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.credentials import connection_requirements as requirements
from app.exceptions import AppError
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.tool import AgentToolLink, Tool
from app.models.tool_connection_wait import ToolConnectionWait
from app.schemas.ag_ui_snapshot import AgUiSnapshotMessageLink
from app.services import ag_ui_snapshot, connection_publish, readiness_cache
from tests import test_connection_requirements_agent_api_p1 as agent_api
from tests import test_tool_connection_wait_start_p11 as web
from tests.authz.e01_support import add_agent, add_credential, seed
from tests.authz.f05_support import CALLER, OWNER, bind, per_user_tool
from tests.authz.g01_support import enforce, runnable
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent
from tests.login_fixture import fixture_access
from tests.test_tool_connection_wait_api_p8 import _path
from tests.test_tool_connection_wait_start_p11 import flags, short_streams, woken  # noqa: F401

pytestmark = pytest.mark.asyncio

ME = f"user:{CALLER}"
VIEWS = {
    "parent-only": ("parent",),
    "child-only": ("child",),
    "both": ("parent", "child"),
    "neither": (),
}


@dataclass
class Tree:
    conversation_id: UUID
    root: Agent
    child: Agent
    child_tool: Tool


async def _tree(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    *,
    own_root: bool,
    views: tuple[str, ...] = (),
    child_tool_required: bool = True,
) -> Tree:
    """The caller's conversation with a parent (the caller's, or OWNER's shared one) and
    OWNER's fixed-identity subagent whose required per-user tool OWNER never connected.
    ``views``: whose settings the caller may
    read beyond their own agents."""
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", InMemorySaver)

    async def child_llm(*_a: object, **_k: object) -> str:
        return "test-fixture"

    monkeypatch.setattr("app.agent_runtime.subagents.resolve_llm_api_key_for_agent", child_llm)
    conversation_id = await seed_conversation_with_agent()
    conversation = await db.get_one(Conversation, conversation_id)
    root = await db.get_one(Agent, conversation.agent_id)
    await seed(db)
    if not own_root:
        root.user_id, root.identity_mode = OWNER, "per_user"
    child = await add_agent(db, owner=OWNER)
    child.identity_mode = "fixed"
    child_tool = await per_user_tool(db, child)
    await db.execute(
        update(AgentToolLink)
        .where(AgentToolLink.tool_id == child_tool.id)
        .values(required=child_tool_required)
    )
    db.add(AgentSubAgentLink(parent_agent_id=root.id, sub_agent_id=child.id, required=True))
    await db.commit()
    seen = {"parent": root, "child": child}
    enforce(
        monkeypatch,
        *runnable(root, account=CALLER),
        *((ME, "can_view_config", f"agent:{seen[who].id}") for who in views),
        (ME, "can_run", f"agent:{child.id}"),
        (f"agent:{root.id}", "can_run", f"agent:{child.id}"),
        (ME, "can_use", f"llm_model:{child.model_id}"),
        (f"user:{OWNER}", "can_use", f"llm_model:{child.model_id}"),
        (f"agent:{child.id}", "can_use", f"tool:{child_tool.id}"),
    )
    readiness_cache.invalidate_all()
    return Tree(conversation_id, root, child, child_tool)


def _owner_item(tool: Tool) -> dict[str, Any]:
    return requirements.requirement(
        reason="expired",
        resource_type="tool",
        resource_id=tool.id,
        resource_name=tool.name,
        subject_user_id=OWNER,
        requester_user_id=CALLER,
        connect_kind="api_key",
        tool_names=[tool.name],
        credential_id=uuid4(),
        definition_key="http_bearer",
    )


def _shows_settings(item: dict[str, Any], tool: Tool) -> bool:
    """``item`` is the owner item of ``tool``: with or without its settings (1-A16)."""
    assert (item["reason"], item["fixable_by"]) == ("owner_repair", "owner")
    assert item["resource"]["name"] == tool.name
    assert item["connect"]["credential_id"] is None
    assert "subject_user_id" not in item
    full = (
        item["resource"].get("id") == str(tool.id),
        item["tool_names"] == [tool.name],
        item["connect"].get("definition_key") == "http_bearer",
    )
    hidden = (
        item["resource"] == {"type": "tool", "name": tool.name},
        item["tool_names"] == [],
        "definition_key" not in item["connect"],
    )
    assert all(full) or all(hidden), item
    return all(full)


@pytest.mark.parametrize("view", list(VIEWS))
async def test_each_agents_settings_decide_what_its_owner_item_shows(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, view: str
) -> None:
    """The publishing step of a start refusal (web and external API): the parent's item
    by the parent's settings, the subagent's by the subagent's."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    tree = await _tree(db, monkeypatch, own_root=False, views=VIEWS[view])
    root_tool = await per_user_tool(db, tree.root)
    error = AppError("credential_binding_required", "connect first", 409)
    requirements.attach(error, [_owner_item(root_tool), _owner_item(tree.child_tool)])

    await connection_publish.publish_for_agent(db, unit_context(CALLER), tree.root.id, error)

    parent, child = requirements.requirements_of(error)
    assert (_shows_settings(parent, root_tool), _shows_settings(child, tree.child_tool)) == (
        "parent" in VIEWS[view],
        "child" in VIEWS[view],
    )


@pytest.mark.parametrize("view", list(VIEWS))
async def test_the_wait_card_shows_the_subagents_tool_by_the_subagents_settings(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, view: str
) -> None:
    """A shared parent's send that waits for its subagent owner's connection: the receipt,
    the wait API and the snapshot show the subagent's tool by the subagent's settings."""
    tree = await _tree(db, monkeypatch, own_root=False, views=VIEWS[view])

    response = await web._post(
        client, tree.conversation_id, web._body(tree.conversation_id), accept=web.RECEIPT
    )

    assert response.status_code == 200, response.text
    [wait] = await web._rows(db, ToolConnectionWait, tree.conversation_id)
    fetched = await client.get(_path(tree.conversation_id, wait.id))
    snapshot = await client.get(f"/api/conversations/{tree.conversation_id}/ag-ui/snapshot")
    assert (fetched.status_code, snapshot.status_code) == (200, 200)
    [shown_wait] = snapshot.json()["connectionWaits"]
    shown = {
        "receipt": response.json()["connectionWait"]["requirements"],
        "wait": fetched.json()["requirements"],
        "snapshot": shown_wait["requirements"],
    }
    expected = "child" in VIEWS[view]
    for where, [item] in shown.items():
        assert _shows_settings(item, tree.child_tool) is expected, where


async def _drop_child(db: AsyncSession, tree: Tree, change: str) -> None:
    await db.execute(
        delete(AgentSubAgentLink).where(AgentSubAgentLink.parent_agent_id == tree.root.id)
    )
    if change == "replaced":
        mine = await add_agent(db, owner=CALLER)
        db.add(AgentSubAgentLink(parent_agent_id=tree.root.id, sub_agent_id=mine.id, required=True))
    await db.commit()
    readiness_cache.invalidate_all()


@pytest.mark.parametrize("change", ["unlinked", "replaced"])
async def test_a_kept_wait_hides_a_former_subagents_tool_once_the_tree_changes(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """A wait kept for a subagent the caller may not read keeps hiding that subagent's tool
    after the parent drops the link, alone or for a subagent the caller may read: a
    resource is shown only by an agent of the run that links it (readiness)."""
    tree = await _tree(db, monkeypatch, own_root=False, views=("parent",))
    response = await web._post(
        client, tree.conversation_id, web._body(tree.conversation_id), accept=web.RECEIPT
    )
    assert response.status_code == 200, response.text
    [wait] = await web._rows(db, ToolConnectionWait, tree.conversation_id)

    await _drop_child(db, tree, change)

    fetched = await client.get(_path(tree.conversation_id, wait.id))
    snapshot = await client.get(f"/api/conversations/{tree.conversation_id}/ag-ui/snapshot")
    assert (fetched.status_code, snapshot.status_code) == (200, 200)
    [shown_wait] = snapshot.json()["connectionWaits"]
    shown = {"wait": fetched.json()["requirements"], "snapshot": shown_wait["requirements"]}
    for where, [item] in shown.items():
        assert _shows_settings(item, tree.child_tool) is False, where


@pytest.mark.parametrize("change", ["unlinked", "replaced"])
async def test_an_old_answers_skipped_tools_hide_a_former_subagents_tool(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """``connectionSkipped`` under an old answer, published with the snapshot's
    visibility after the parent dropped the subagent: the former subagent's tool stays
    hidden, the parent's own tool still shows its settings."""
    tree = await _tree(
        db, monkeypatch, own_root=False, views=("parent",), child_tool_required=False
    )
    root_tool = await per_user_tool(db, tree.root)
    run = ConversationRun(
        id=uuid4(),
        metadata_json={
            requirements.SKIPPED_KEY: [
                {**_owner_item(root_tool), "required": False},
                {**_owner_item(tree.child_tool), "required": False},
            ]
        },
    )
    await _drop_child(db, tree, change)
    viewable = await connection_publish.config_viewable_for(db, unit_context(CALLER), tree.root.id)
    links = [
        AgUiSnapshotMessageLink(message_id="q", physical_run_id=str(run.id)),
        AgUiSnapshotMessageLink(message_id="a", physical_run_id=str(run.id)),
    ]
    messages = [
        {"id": "q", "role": "user", "content": "hi"},
        {"id": "a", "role": "assistant", "content": "answer"},
    ]

    ag_ui_snapshot._attach_connection_skipped(
        messages,
        links,
        ag_ui_snapshot._skipped_by_run({run.id: run}),
        unit_context(CALLER),
        can_view_config=viewable,
    )

    parent, child = links[-1].connection_skipped or []
    assert (_shows_settings(parent, root_tool), _shows_settings(child, tree.child_tool)) == (
        True,
        False,
    )


@pytest.mark.parametrize("view", list(VIEWS))
async def test_a_web_start_refusal_shows_the_subagents_tool_by_its_settings(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, view: str
) -> None:
    """Without the wait flag the shared parent's start is refused with 409 and nothing is
    kept; its card shows the subagent's tool by the subagent's settings."""
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", False)
    tree = await _tree(db, monkeypatch, own_root=False, views=VIEWS[view])

    response = await web._post(
        client, tree.conversation_id, web._body(tree.conversation_id), waits=False
    )

    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "credential_binding_required"
    [item] = error["details"]["connection"]["requirements"]
    assert _shows_settings(item, tree.child_tool) is ("child" in VIEWS[view])
    await web._nothing_kept(db, tree.conversation_id)


@pytest.mark.parametrize("route", ["wait", "stream"])
async def test_the_agent_api_hides_a_subagents_tool_from_the_parents_owner(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    """The external Agent API: the key owner sees their own agent's settings, not those
    of the subagent someone else owns."""
    public_id, cleartext, root = await agent_api._seed(db, monkeypatch)
    agent_api._never(monkeypatch)

    async def child_llm(*_a: object, **_k: object) -> str:
        return "test-fixture"

    monkeypatch.setattr("app.agent_runtime.subagents.resolve_llm_api_key_for_agent", child_llm)
    await seed(db)
    child = await add_agent(db, owner=OWNER)
    child.identity_mode = "fixed"
    tool = await per_user_tool(db, child)
    await db.execute(
        update(AgentToolLink).where(AgentToolLink.tool_id == tool.id).values(required=True)
    )
    db.add(AgentSubAgentLink(parent_agent_id=root.id, sub_agent_id=child.id, required=True))
    await db.commit()
    enforce(
        monkeypatch,
        *runnable(root, account=CALLER),
        (ME, "can_deploy", f"agent:{root.id}"),
        (ME, "can_run", f"agent:{child.id}"),
        (f"agent:{root.id}", "can_run", f"agent:{child.id}"),
        (ME, "can_use", f"llm_model:{child.model_id}"),
        (f"user:{OWNER}", "can_use", f"llm_model:{child.model_id}"),
        (f"agent:{child.id}", "can_use", f"tool:{tool.id}"),
    )
    readiness_cache.invalidate_all()

    response = await agent_api._call(client, cleartext, public_id, route)

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "credential_binding_required"
    [item] = agent_api._requirements(response)
    assert _shows_settings(item, tool) is False


async def _kept(db: AsyncSession, conversation_id: UUID) -> tuple[int, int, int]:
    return (
        len(await web._rows(db, ConversationRunInput, conversation_id)),
        len(await web._rows(db, ToolConnectionWait, conversation_id)),
        len(await web._rows(db, ConversationRun, conversation_id)),
    )


@pytest.mark.parametrize("own_root", [True, False])
@pytest.mark.parametrize("waits", [True, False])
@pytest.mark.parametrize("child_tool_required", [True, False])
async def test_a_start_the_answer_reader_refuses_keeps_nothing(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    own_root: bool,
    waits: bool,
    child_tool_required: bool,
) -> None:
    """Someone else's subagent uses its owner's key and that key cannot be checked: the
    conversation cannot be read (the snapshot says why), so a start is refused with the same
    answer before an input, a wait, a receipt or a run is saved; sending again, with the
    same run id or a new one, keeps nothing either."""
    tree = await _tree(db, monkeypatch, own_root=own_root, child_tool_required=child_tool_required)
    unreadable = await add_credential(db, owner=OWNER)
    await bind(db, OWNER, "tool", tree.child_tool.id, unreadable)
    client.cookies.set(settings.cookie_name_access, await fixture_access(TEST_USER_ID))
    snapshot = await client.get(f"/api/conversations/{tree.conversation_id}/ag-ui/snapshot")
    assert snapshot.status_code == 503
    assert snapshot.json()["error"]["code"] == "CONVERSATION_KEYS_UNAVAILABLE"

    for run_id in ("sdkwaitone", "sdkwaitone", "sdkwaittwo"):
        response = await web._post(
            client,
            tree.conversation_id,
            web._body(tree.conversation_id, run_id),
            waits=waits,
            accept=web.RECEIPT,
        )
        assert response.status_code == 503, (run_id, response.text)
        assert response.json()["error"] == snapshot.json()["error"]
        await web._nothing_kept(db, tree.conversation_id)


@pytest.mark.parametrize("own_root", [True, False])
async def test_an_accepted_wait_is_one_input_and_one_wait_also_when_sent_again(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, own_root: bool
) -> None:
    """A send that waits for its subagent's owner: one input and one wait the
    receipt names; the same run id again answers the same receipt and saves nothing new."""
    tree = await _tree(db, monkeypatch, own_root=own_root, views=("parent",))

    answers = [
        await web._post(
            client, tree.conversation_id, web._body(tree.conversation_id), accept=web.RECEIPT
        )
        for _ in range(2)
    ]

    assert [answer.status_code for answer in answers] == [200, 200]
    [queued] = await web._rows(db, ConversationRunInput, tree.conversation_id)
    [wait] = await web._rows(db, ToolConnectionWait, tree.conversation_id)
    assert len(await web._rows(db, AgUiCommandReceipt, tree.conversation_id)) == 1
    for answer in answers:
        body = answer.json()
        assert body["inputId"] == str(queued.id)
        assert body["connectionWait"]["waitId"] == str(wait.id)
    assert wait.input_id == queued.id
    assert await _kept(db, tree.conversation_id) == (1, 1, 0)
