"""Tool connection card, step 1-2: connection requirements on start-stage errors.

Promises checked here (spec "연결 요구 형식", 1-2; acceptance 1-A7, 1-A8, 1-A16, 1-A18
server part, 1-A20 server part, 1-A24):

* a missing or broken connection error keeps its code and ``details.resources`` and adds
  ``details.connection.requirements`` only when the card flag is on;
* ``fixable_by`` is the credential owner (else the run account) compared with the
  requester; somebody else's connection is ``owner_repair``/``notify_owner``;
* what leaves the server is ``to_public``: no other user's credential id, and a viewer
  who cannot see the agent's settings gets only the name and reason of an owner item.
"""

from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.identity import derive_child_agent_run_identity
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.credentials import run_resolution
from app.exception_handlers import register_exception_handlers
from app.exceptions import AppError
from app.mcp.auth import ResolvedMcpAuth
from app.models.agent_subagent import AgentSubAgentLink
from app.models.tool import AgentToolLink
from app.services import chat_service, readiness_cache, readiness_gate
from app.services.readiness_items import ReadinessItem
from tests.authz.e01_support import add_agent, seed
from tests.authz.f05_support import (
    CALLER,
    OWNER,
    bind,
    enforce,
    identity,
    loaded,
    per_user_server,
    per_user_tool,
    require_links,
    run_config,
    secret,
    shared_agent,
)
from tests.authz.g01_support import enforce as g01_enforce
from tests.authz.g01_support import runnable
from tests.authz.unit_scope_fixture import unit_context

ME = f"user:{CALLER}"


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> None:
    await seed(db)


@pytest.fixture
def card_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)


def _connection(error: AppError) -> list[dict[str, Any]]:
    return requirements.requirements_of(error)


async def _refused(db: AsyncSession, agent: Any, authz: Any) -> AppError:
    await require_links(db, agent)
    with pytest.raises(AppError) as caught:
        await run_config(db, agent, authz)
    return caught.value


async def test_a_missing_binding_keeps_resources_and_adds_my_requirement(
    db: AsyncSession, card_on: None
) -> None:
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{tool.id}"))
    error = await _refused(db, agent, authz)
    assert error.code == "credential_binding_required"
    assert error.details["resources"] == [  # type: ignore[index]
        {"resource_type": "tool", "resource_id": str(tool.id), "reason": "missing"}
    ]
    [req] = _connection(error)
    assert req["version"] == 1
    assert (req["reason"], req["fixable_by"], req["phase"]) == ("missing", "me", "admission")
    assert req["resource"] == {"type": "tool", "id": str(tool.id), "name": tool.name}
    assert req["tool_names"] == [tool.name]
    assert req["connect"]["kind"] == "binding"
    assert req["connect"]["credential_id"] is None


async def test_without_the_card_flag_nothing_is_added(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{tool.id}"))
    error = await _refused(db, agent, authz)
    assert error.code == "credential_binding_required"
    assert "connection" not in error.details  # type: ignore[operator]


async def test_my_own_unusable_credential_asks_to_reconnect_it(
    db: AsyncSession, card_on: None
) -> None:
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    mine = await secret(db, CALLER, "caller-conn")
    mine.status = "disabled"
    await bind(db, CALLER, "tool", tool.id, mine)
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{tool.id}"))
    error = await _refused(db, agent, authz)
    assert error.details["resources"][0]["reason"] == "unusable"  # type: ignore[index]
    [req] = _connection(error)
    assert (req["reason"], req["fixable_by"]) == ("expired", "me")
    assert req["connect"]["kind"] == "api_key"
    assert req["connect"]["credential_id"] == str(mine.id)
    mine_view = requirements.to_public(req, viewer_user_id=CALLER, can_view_config=False)
    assert mine_view["connect"]["credential_id"] == str(mine.id)
    other_view = requirements.to_public(req, viewer_user_id=OWNER, can_view_config=True)
    assert other_view["connect"]["credential_id"] is None
    assert "subject_user_id" not in mine_view


async def test_a_binding_of_another_definition_must_be_rebound(
    db: AsyncSession, card_on: None
) -> None:
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    await bind(db, CALLER, "tool", tool.id, await secret(db, CALLER, "x", "http_api_key"))
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{tool.id}"))
    [req] = _connection(await _refused(db, agent, authz))
    assert (req["reason"], req["connect"]["kind"]) == ("missing", "binding")
    assert req["connect"]["credential_id"] is None


async def test_a_fixed_agent_without_the_owners_binding_is_an_owner_repair(
    db: AsyncSession, card_on: None
) -> None:
    """1-A8: the requester gets no binding button for the owner's connection."""
    agent = await shared_agent(db, mode="fixed")
    tool = await per_user_tool(db, agent)
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"), (f"agent:{agent.id}", "can_use", f"tool:{tool.id}")
    )
    [req] = _connection(await _refused(db, agent, authz))
    assert (req["reason"], req["fixable_by"]) == ("owner_repair", "owner")
    assert req["connect"]["kind"] == "notify_owner"
    assert req["connect"]["owner_has_credential"] is False
    assert req["connect"]["owner_notified"] is False
    hidden = requirements.to_public(req, viewer_user_id=CALLER, can_view_config=False)
    assert hidden["resource"] == {"type": "tool", "name": tool.name}
    assert hidden["tool_names"] == []
    assert "definition_key" not in hidden["connect"]
    assert hidden["connect"]["kind"] == "notify_owner"


async def test_an_unusable_shared_credential_of_the_owner_is_an_owner_repair(
    db: AsyncSession, card_on: None
) -> None:
    """1-A7: ``shared_unusable`` carries the owner's credential id inside only."""
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    credential = await secret(db, OWNER, "owner-shared")
    tool.credential_mode, tool.credential_id = "shared", credential.id
    credential.status = "disabled"
    await db.commit()
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{tool.id}"))
    error = await _refused(db, agent, authz)
    assert error.code == "CREDENTIAL_SUBJECT_MISMATCH"
    assert error.message == "credential is not available for this agent run identity"
    [req] = _connection(error)
    assert (req["reason"], req["connect"]["kind"]) == ("owner_repair", "notify_owner")
    assert req["connect"]["credential_id"] == str(credential.id)
    assert req["connect"]["owner_has_credential"] is True
    public = requirements.to_public(req, viewer_user_id=CALLER, can_view_config=True)
    assert public["connect"]["credential_id"] is None
    assert public["resource"]["id"] == str(tool.id)


@pytest.mark.parametrize("reason", ["identity", "company", "room_scope", "not_found"])
def test_other_subject_mismatches_are_not_requirements(card_on: None, reason: str) -> None:
    error = run_resolution.subject_mismatch(reason=reason)  # type: ignore[arg-type]
    assert error.details is None


async def test_a_refused_mcp_refresh_hides_the_provider_text(
    db: AsyncSession, card_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await shared_agent(db)
    server = await per_user_server(db, agent)
    server.credential_definition_key = "mcp_oauth2"
    oauth = await secret(db, CALLER, "tok", definition_key="mcp_oauth2")
    await bind(db, CALLER, "mcp_server", server.id, oauth)
    raw = "invalid_grant: refresh token revoked at provider"

    async def refused(*_: object, **__: object) -> ResolvedMcpAuth:
        return ResolvedMcpAuth(credentials=None, headers={}, error=raw, status="auth_needed")

    monkeypatch.setattr(run_resolution, "resolve_mcp_auth", refused)
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"mcp_server:{server.id}")
    )
    error = await _refused(db, agent, authz)
    assert error.code == "MCP_CREDENTIAL_AUTH_NEEDED" and error.status == 422
    assert error.message == f"{server.name} 계정 연결이 만료됐어요."
    assert raw not in str(error.details)
    [req] = _connection(error)
    assert (req["reason"], req["fixable_by"], req["connect"]["kind"]) == ("expired", "me", "oauth")
    assert req["resource"]["type"] == "mcp_server"


async def test_without_the_flag_the_mcp_message_is_unchanged(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    agent = await shared_agent(db)
    server = await per_user_server(db, agent)
    await bind(db, CALLER, "mcp_server", server.id, await secret(db, CALLER, "tok"))

    async def refused(*_: object, **__: object) -> ResolvedMcpAuth:
        return ResolvedMcpAuth(credentials=None, headers={}, error="raw", status="auth_needed")

    monkeypatch.setattr(run_resolution, "resolve_mcp_auth", refused)
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"mcp_server:{server.id}")
    )
    error = await _refused(db, agent, authz)
    assert (error.message, error.details) == ("raw", None)


def test_a_company_credential_refresh_failure_is_not_a_requirement() -> None:
    assert (
        requirements.from_mcp_auth(
            server_id=uuid4(),
            server_name="Confluence",
            credential_id=uuid4(),
            credential_user_id=None,
            definition_key="mcp_oauth2",
            requester_user_id=CALLER,
        )
        is None
    )


def _owner_item(credential_id: UUID | None) -> dict[str, Any]:
    return requirements.requirement(
        reason="expired",
        resource_type="mcp_server",
        resource_id=uuid4(),
        resource_name="Confluence",
        subject_user_id=OWNER,
        requester_user_id=CALLER,
        connect_kind="oauth",
        tool_names=["confluence_search"],
        credential_id=credential_id,
        definition_key="mcp_oauth2",
    )


def test_an_owner_item_says_whether_the_owner_has_a_credential() -> None:
    """1-A20 (server): ``owner_has_credential`` picks ownerRepairManual vs ownerSetup."""
    assert _owner_item(uuid4())["connect"]["owner_has_credential"] is True
    assert _owner_item(None)["connect"]["owner_has_credential"] is False


def test_a_viewer_without_config_access_sees_only_name_and_reason() -> None:
    """1-A16."""
    public = requirements.to_public(
        _owner_item(uuid4()), viewer_user_id=CALLER, can_view_config=False
    )
    assert public["resource"] == {"type": "mcp_server", "name": "Confluence"}
    assert public["tool_names"] == []
    assert public["connect"] == {
        "kind": "notify_owner",
        "credential_id": None,
        "scope": None,
        "owner_notified": False,
        "owner_has_credential": True,
    }


def _ready(result: str, kind: str = "mcp_server") -> ReadinessItem:
    return ReadinessItem(kind=kind, agent_id=uuid4(), required=True, result=result)  # type: ignore[arg-type]


async def test_the_enforce_gate_hands_an_owner_item_to_start_resolution(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1-A24: enforce mode, the fixed agent owner never connected the required tool. Without
    the flag the start ends in ``agent_not_ready``; with it the gate lets the start through
    and resolution answers with the owner's connection requirement."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    agent = await shared_agent(db, mode="fixed")
    tool = await per_user_tool(db, agent)
    await db.execute(
        update(AgentToolLink).where(AgentToolLink.tool_id == tool.id).values(required=True)
    )
    await db.commit()
    readiness_cache.invalidate_all()
    service = g01_enforce(
        monkeypatch, *runnable(agent), (f"agent:{agent.id}", "can_use", f"tool:{tool.id}")
    )
    context = unit_context(CALLER)
    with pytest.raises(AppError) as blocked:
        await readiness_gate.require_agent_ready(db, context, agent.id, authz=service)
    assert blocked.value.code == "agent_not_ready"

    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    readiness_cache.invalidate_all()
    await readiness_gate.require_agent_ready(db, context, agent.id, authz=service)
    error = await _refused(db, agent, service)
    assert error.code == "credential_binding_required"
    [req] = _connection(error)
    assert (req["reason"], req["connect"]["kind"]) == ("owner_repair", "notify_owner")


async def test_the_enforce_gate_hands_a_subagents_owner_item_to_start_resolution(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1-A24 for a required subagent: the fixed subagent's owner never connected its required
    tool. Without the flag the start ends in ``agent_not_ready``; with it the gate lets the
    start through and building the subagent answers with the owner's connection requirement."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    root = await add_agent(db, owner=CALLER)
    child = await add_agent(db, owner=OWNER)
    child.identity_mode = "fixed"
    tool = await per_user_tool(db, child)
    await db.execute(
        update(AgentToolLink).where(AgentToolLink.tool_id == tool.id).values(required=True)
    )
    db.add(AgentSubAgentLink(parent_agent_id=root.id, sub_agent_id=child.id, required=True))
    await db.commit()
    readiness_cache.invalidate_all()
    service = g01_enforce(
        monkeypatch,
        *runnable(root, account=CALLER),
        (ME, "can_run", f"agent:{child.id}"),
        (f"agent:{root.id}", "can_run", f"agent:{child.id}"),
        (ME, "can_use", f"llm_model:{child.model_id}"),
        (f"user:{OWNER}", "can_use", f"llm_model:{child.model_id}"),
        (f"agent:{child.id}", "can_use", f"tool:{tool.id}"),
    )
    context = unit_context(CALLER)
    with pytest.raises(AppError) as blocked:
        await readiness_gate.require_agent_ready(db, context, root.id, authz=service)
    assert blocked.value.code == "agent_not_ready"

    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    readiness_cache.invalidate_all()
    await readiness_gate.require_agent_ready(db, context, root.id, authz=service)
    subagent = await loaded(db, child)
    with pytest.raises(AppError) as refused:
        await chat_service.prepare_authorized_runtime(
            subagent,
            path="subagent",
            context=context,
            db=db,
            identity=derive_child_agent_run_identity(identity(root, CALLER), subagent),
            authz=service,
            root=False,
            parent_required=True,
        )
    assert refused.value.code == "credential_binding_required"
    [req] = _connection(refused.value)
    assert (req["reason"], req["connect"]["kind"]) == ("owner_repair", "notify_owner")
    assert (req["resource"]["id"], req["tool_names"]) == (str(tool.id), [tool.name])


def test_the_gate_still_blocks_owner_items_resolution_does_not_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The LLM credential and a shared resource whose credential row is gone keep the
    readiness dialog even with the flag; a tool or MCP owner item, the root's or a
    subagent's, is left to resolution."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    assert not readiness_gate._blocks_start([_ready("owner_must_connect")])
    assert not readiness_gate._blocks_start([_ready("owner_must_connect", "tool")])
    assert readiness_gate._blocks_start([_ready("owner_must_connect", "llm_model")])
    gone = _ready("owner_must_connect")
    gone.credential = {"mode": "shared", "status": "missing"}
    assert readiness_gate._blocks_start([gone])
    assert readiness_gate._blocks_start([_ready("no_permission")])
    assert readiness_gate._blocks_start([_ready("unavailable")])


async def test_a_refused_refresh_of_the_owners_shared_mcp_is_an_owner_repair(
    db: AsyncSession, card_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1-A7 (auth_needed): the shared credential passes as usable, the refresh fails."""
    agent = await shared_agent(db)
    server = await per_user_server(db, agent)
    credential = await secret(db, OWNER, "owner-token")
    server.credential_mode, server.credential_id = "shared", credential.id
    await db.commit()

    async def refused(*_: object, **__: object) -> ResolvedMcpAuth:
        return ResolvedMcpAuth(credentials=None, headers={}, error="raw", status="auth_needed")

    monkeypatch.setattr(run_resolution, "resolve_mcp_auth", refused)
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"mcp_server:{server.id}")
    )
    error = await _refused(db, agent, authz)
    assert error.code == "MCP_CREDENTIAL_AUTH_NEEDED"
    [req] = _connection(error)
    assert (req["reason"], req["fixable_by"]) == ("owner_repair", "owner")
    assert req["connect"]["kind"] == "notify_owner"
    assert req["connect"]["owner_has_credential"] is True
    public = requirements.to_public(req, viewer_user_id=CALLER, can_view_config=True)
    assert public["connect"]["credential_id"] is None
    assert public["resource"]["id"] == str(server.id)


@pytest.mark.parametrize("viewable", [True, False])
async def test_the_submit_path_publishes_with_the_viewers_config_access(
    db: AsyncSession, card_on: None, monkeypatch: pytest.MonkeyPatch, viewable: bool
) -> None:
    """``publish_for_agent``: a viewer who may see the agent's settings keeps the resource
    id of an owner item; one who may not gets the name and reason only."""
    from app.services import connection_publish, readiness_service

    agent = await shared_agent(db)

    async def config_viewable(*_: object) -> set[UUID]:
        return {agent.id} if viewable else set()

    monkeypatch.setattr(readiness_service, "config_viewable", config_viewable)
    g01_enforce(monkeypatch, *runnable(agent))
    server = await per_user_server(db, agent)
    item = _owner_item(uuid4())
    item["resource"]["id"] = str(server.id)
    error = run_resolution.subject_mismatch(reason="shared_unusable", connection=item)
    await connection_publish.publish_for_agent(db, unit_context(CALLER), agent.id, error)
    [public] = _connection(error)
    assert ("id" in public["resource"]) is viewable
    assert public["connect"]["credential_id"] is None
    assert "subject_user_id" not in public
    assert requirements.is_published(error)


def test_publishing_twice_keeps_what_the_viewer_may_see() -> None:
    mine = requirements.requirement(
        reason="expired",
        resource_type="mcp_server",
        resource_id=uuid4(),
        resource_name="Confluence",
        subject_user_id=CALLER,
        requester_user_id=CALLER,
        connect_kind="oauth",
        credential_id=uuid4(),
    )
    once = requirements.to_public(mine, viewer_user_id=CALLER, can_view_config=False)
    twice = requirements.to_public(once, viewer_user_id=None, can_view_config=False)
    assert twice == once and once["connect"]["credential_id"] is not None


def test_a_viewer_who_is_not_the_fixer_sees_an_owner_item() -> None:
    mine = requirements.requirement(
        reason="expired",
        resource_type="mcp_server",
        resource_id=uuid4(),
        resource_name="Confluence",
        subject_user_id=CALLER,
        requester_user_id=CALLER,
        connect_kind="oauth",
        credential_id=uuid4(),
    )
    seen = requirements.to_public(mine, viewer_user_id=OWNER, can_view_config=False)
    assert (seen["reason"], seen["fixable_by"]) == ("owner_repair", "owner")
    assert seen["connect"]["kind"] == "notify_owner"
    assert seen["connect"]["credential_id"] is None
    assert "id" not in seen["resource"]


async def test_the_http_handler_never_leaks_internal_values(card_on: None) -> None:
    app = FastAPI()
    register_exception_handlers(app)
    item = _owner_item(uuid4())

    @app.get("/boom")
    async def boom() -> None:
        error = run_resolution.subject_mismatch(reason="shared_unusable", connection=item)
        raise error

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await client.get("/boom")
    assert response.status_code == 422
    [public] = response.json()["error"]["details"]["connection"]["requirements"]
    assert "subject_user_id" not in public
    assert public["connect"]["credential_id"] is None
    assert "id" not in public["resource"]
    assert str(item["connect"]["credential_id"]) not in response.text
