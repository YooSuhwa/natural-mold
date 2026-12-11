"""Tool connection card, step 1-1: a run starts without its optional tools whose connection
is missing or broken, and says so under the answer.

Promises (acceptance 1-A1, 1-A25, 1-A27, 1-A28):

* with the card flag, an optional tool (readiness ``required`` is false) without a usable
  connection (no binding, a refused refresh, an unusable shared credential, a provider
  outage) is left out of the run's tools; the run starts and the requirement is kept in
  the run's ``metadata_json["connection_skipped"]``;
* a required tool still blocks the start with its requirement; without the flag nothing
  changes;
* one MCP server is resolved once per run however many of its tools are attached;
* a read-only build (approval settings) keeps every tool and raises nothing;
* the snapshot shows the skipped tools under the run's last answer, as the viewer may see.
"""

from __future__ import annotations

import dataclasses
import time
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.runtime_access_planner import RuntimeAccessPlan, link_required
from app.config import settings
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.snapshot import protect_snapshot
from app.credentials import connection_requirements as requirements
from app.credentials import run_resolution, tenant_encryption
from app.credentials.registry import registry
from app.exceptions import AppError
from app.mcp.auth import ResolvedMcpAuth
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.credential_audit_log import CredentialAuditLog
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.tool import AgentToolLink
from app.schemas.ag_ui_snapshot import AgUiSnapshot, AgUiSnapshotMessageLink
from app.services import (
    ag_ui_snapshot,
    agent_execution_runtime,
    chat_service,
    conversation_run_service,
    readiness_cache,
    readiness_gate,
)
from app.services.authorized_runtime import prepare_authorized_runtime
from tests.authz.agent_execution_runtime_fixture import runtime_request
from tests.authz.d04_support import add_tool
from tests.authz.e01_support import add_agent, add_credential, seed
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
    secret,
    shared_agent,
)
from tests.authz.g01_support import enforce as g01_enforce
from tests.authz.g01_support import runnable
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TestSession

ME = f"user:{CALLER}"
URL = "https://issuer.example/token"


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> None:
    await seed(db)


@pytest.fixture
def card_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)


async def _build(
    db: AsyncSession, agent: Any, authz: Any, *, read_only: bool = False
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    skipped: list[dict[str, Any]] = []
    configs = await chat_service.build_tools_config(
        await loaded(db, agent),
        context=unit_context(CALLER),
        db=db,
        identity=identity(agent, CALLER),
        read_only=read_only,
        authz=authz,
        skipped=skipped,
    )
    return configs, skipped


async def _with_required_tool(db: AsyncSession, agent: Any) -> Any:
    """A required tool of the caller's own that needs no connection: the run keeps it."""
    tool = await add_tool(db, owner=CALLER)
    db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id, required=True))
    await db.commit()
    return tool


def _ids(configs: list[dict[str, Any]]) -> set[str]:
    return {str(config["tool_id"]) for config in configs}


async def _expired_oauth(db: AsyncSession, owner: Any = CALLER) -> Credential:
    credential = await add_credential(db, owner=owner, definition_key="mcp_oauth2")
    await tenant_encryption.seal(
        credential,
        {
            "access_token": "old",
            "refresh_token": "refresh-1",
            "expires_at": time.time() - 100,
            "access_token_url": URL,
            "client_id": "cid",
            "authentication": "none",
        },
        db=db,
    )
    await db.commit()
    return credential


def _provider(monkeypatch: pytest.MonkeyPatch, outcome: BaseException | None) -> list[str]:
    calls: list[str] = []

    async def refresh(credentials: dict[str, Any]) -> dict[str, Any]:
        calls.append(str(credentials.get("refresh_token")))
        if outcome is not None:
            raise outcome
        return {"access_token": "fresh", "refresh_token": "r2", "expires_at": time.time() + 3600}

    monkeypatch.setattr(registry.require("mcp_oauth2"), "pre_authentication", refresh)
    return calls


def _status(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", URL)
    return httpx.HTTPStatusError(
        f"{code} from provider", request=request, response=httpx.Response(code, request=request)
    )


async def _oauth_server(db: AsyncSession, agent: Any) -> Any:
    server = await per_user_server(db, agent)
    server.credential_definition_key = "mcp_oauth2"
    await bind(db, CALLER, "mcp_server", server.id, await _expired_oauth(db))
    return server


# 1-A1 ---------------------------------------------------------------------------------


async def test_an_optional_tool_without_a_binding_is_left_out(
    db: AsyncSession, card_on: None
) -> None:
    agent = await shared_agent(db)
    kept = await _with_required_tool(db, agent)
    optional = await per_user_tool(db, agent)
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{optional.id}"))
    configs, skipped = await _build(db, agent, authz)
    assert _ids(configs) == {str(kept.id)}
    [item] = skipped
    assert (item["reason"], item["required"], item["fixable_by"]) == ("missing", False, "me")
    assert item["resource"] == {"type": "tool", "id": str(optional.id), "name": optional.name}
    assert item["tool_names"] == [optional.name]
    assert item["connect"]["kind"] == "binding"


async def test_an_optional_mcp_whose_refresh_is_refused_is_left_out(
    db: AsyncSession, card_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await shared_agent(db)
    kept = await _with_required_tool(db, agent)
    server = await _oauth_server(db, agent)
    _provider(monkeypatch, _status(400))
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"mcp_server:{server.id}")
    )
    configs, skipped = await _build(db, agent, authz)
    assert _ids(configs) == {str(kept.id)}
    [item] = skipped
    assert (item["reason"], item["required"], item["connect"]["kind"]) == (
        "expired",
        False,
        "oauth",
    )
    assert item["resource"]["id"] == str(server.id)
    assert item["tool_names"] == [f"{server.name}-tool"]
    # A resume may leave the same link out again, but not this server as another run
    # account left it out (a fixed-identity child's): it fails as before.
    left_out = requirements.left_out_of(skipped)
    with run_resolution.connections_strict(left_out):
        configs, again = await _build(db, agent, authz)
    assert _ids(configs) == {str(kept.id)} and requirements.left_out_of(again) == left_out
    [(kind, resource_id, _subject)] = left_out
    elsewhere = {(kind, resource_id, str(uuid4()))}
    with run_resolution.connections_strict(elsewhere), pytest.raises(AppError):
        await _build(db, agent, authz)


async def test_an_optional_tool_on_an_unusable_shared_credential_is_left_out(
    db: AsyncSession, card_on: None
) -> None:
    agent = await shared_agent(db)
    kept = await _with_required_tool(db, agent)
    tool = await per_user_tool(db, agent)
    credential = await secret(db, OWNER, "owner-conn")
    credential.status = "disabled"
    tool.credential_mode, tool.credential_id = "shared", credential.id
    await db.commit()
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{tool.id}"))
    configs, skipped = await _build(db, agent, authz)
    assert _ids(configs) == {str(kept.id)}
    [item] = skipped
    assert (item["reason"], item["fixable_by"], item["required"]) == (
        "owner_repair",
        "owner",
        False,
    )


async def test_an_optional_mcp_without_a_binding_is_left_out(
    db: AsyncSession, card_on: None
) -> None:
    agent = await shared_agent(db)
    kept = await _with_required_tool(db, agent)
    server = await per_user_server(db, agent)
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"mcp_server:{server.id}")
    )
    configs, skipped = await _build(db, agent, authz)
    assert _ids(configs) == {str(kept.id)}
    [item] = skipped
    assert (item["reason"], item["required"], item["fixable_by"]) == ("missing", False, "me")
    assert item["resource"] == {"type": "mcp_server", "id": str(server.id), "name": server.name}
    assert item["tool_names"] == [f"{server.name}-tool"]


async def test_an_optional_mcp_on_an_unusable_shared_credential_is_left_out(
    db: AsyncSession, card_on: None
) -> None:
    agent = await shared_agent(db)
    kept = await _with_required_tool(db, agent)
    server = await per_user_server(db, agent)
    credential = await secret(db, OWNER, "owner-conn")
    credential.status = "disabled"
    server.credential_mode, server.credential_id = "shared", credential.id
    await db.commit()
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"mcp_server:{server.id}")
    )
    configs, skipped = await _build(db, agent, authz)
    assert _ids(configs) == {str(kept.id)}
    [item] = skipped
    assert (item["reason"], item["fixable_by"], item["required"]) == (
        "owner_repair",
        "owner",
        False,
    )
    assert item["resource"]["type"] == "mcp_server"


async def test_an_optional_mcp_on_provider_trouble_is_left_out_as_transient(
    db: AsyncSession, card_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await shared_agent(db)
    server = await _oauth_server(db, agent)
    _provider(monkeypatch, _status(503))
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"mcp_server:{server.id}")
    )
    configs, skipped = await _build(db, agent, authz)
    assert configs == []
    [item] = skipped
    assert (item["reason"], item["connect"]["kind"]) == ("transient", "none")


async def test_a_required_tool_still_blocks_with_its_requirement(
    db: AsyncSession, card_on: None
) -> None:
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    await require_links(db, agent)
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{tool.id}"))
    with pytest.raises(AppError) as caught:
        await _build(db, agent, authz)
    assert caught.value.code == "credential_binding_required"
    [req] = requirements.requirements_of(caught.value)
    assert req["required"] is True


async def test_without_the_flag_an_optional_tool_still_blocks(db: AsyncSession) -> None:
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{tool.id}"))
    with pytest.raises(AppError) as caught:
        await _build(db, agent, authz)
    assert caught.value.code == "credential_binding_required"


# 1-A25 --------------------------------------------------------------------------------


async def test_one_server_is_refreshed_and_audited_once_for_all_its_tools(
    db: AsyncSession, card_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await shared_agent(db)
    server = await _oauth_server(db, agent)
    for index in range(4):
        extra = McpTool(server_id=server.id, name=f"extra-{index}", input_schema={})
        db.add(extra)
        await db.flush()
        db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=extra.id))
    await db.commit()
    calls = _provider(monkeypatch, _status(400))
    resolved: list[object] = []
    real = run_resolution.resolve_mcp_auth

    async def counted(*args: Any, **kwargs: Any) -> Any:
        resolved.append(kwargs.get("credential_id"))
        return await real(*args, **kwargs)

    monkeypatch.setattr(run_resolution, "resolve_mcp_auth", counted)
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"mcp_server:{server.id}")
    )
    configs, skipped = await _build(db, agent, authz)
    assert configs == [] and len(resolved) == 1 and calls == ["refresh-1"]
    [item] = skipped
    assert sorted(item["tool_names"]) == sorted(
        [f"{server.name}-tool", *(f"extra-{index}" for index in range(4))]
    )
    audits = (await db.scalars(select(CredentialAuditLog.action))).all()
    assert audits.count("refresh") == 1


# 1-A28 --------------------------------------------------------------------------------


async def test_a_read_only_build_keeps_the_unconnected_optional_tool(
    db: AsyncSession, card_on: None
) -> None:
    """The approval settings screen lists every tool."""
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{tool.id}"))
    configs, skipped = await _build(db, agent, authz, read_only=True)
    assert str(tool.id) in _ids(configs) and skipped == []


# required: one value for readiness and runs -------------------------------------------


def test_a_link_is_required_by_its_classified_value_else_its_own() -> None:
    target = uuid4()
    assert link_required({("tool", target): True}, "tool", target, False) is True
    assert link_required({}, "tool", target, True) is True
    assert link_required({}, "tool", target, False) is False


def test_a_childs_links_are_required_only_when_its_parent_link_is() -> None:
    target = uuid4()
    plan = RuntimeAccessPlan(
        agent=None,  # type: ignore[arg-type]
        subject=None,  # type: ignore[arg-type]
        tool_links=(),
        mcp_tool_links=(),
        skill_links=(),
        sub_agent_links=(),
        required={("tool", target): True},
    )
    assert plan.required_of("tool", target, False) is True
    child = dataclasses.replace(plan, parent_required=False)
    assert child.required_of("tool", target, True) is False


# 1-A27 and run metadata ---------------------------------------------------------------


async def test_the_external_api_starts_without_the_optional_tool_and_records_it(
    db: AsyncSession, card_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Enforce mode: the readiness gate lets the start through (no 409), the prepared
    runtime leaves the optional tool out and the run start keeps it on the run."""
    agent = await shared_agent(db)
    kept = await _with_required_tool(db, agent)
    optional = await per_user_tool(db, agent)
    readiness_cache.invalidate_all()
    authz = g01_enforce(monkeypatch, *runnable(agent), (ME, "can_use", f"tool:{optional.id}"))
    await readiness_gate.require_agent_ready(db, unit_context(CALLER), agent.id, authz=authz)
    runtime = await prepare_authorized_runtime(
        await loaded(db, agent),
        path="api",
        context=unit_context(CALLER),
        db=db,
        identity=identity(agent, CALLER),
        authz=authz,
    )
    assert _ids(runtime.tools_config) == {str(kept.id)}
    [item] = runtime.connection_skipped
    assert item["resource"]["id"] == str(optional.id)
    assert runtime.plan.connection_skipped == (item,)

    run_agent = await add_agent(db, owner=CALLER)
    conversation = Conversation(
        agent_id=run_agent.id,
        user_id=CALLER,
        org_id=run_agent.org_id,
        tenant_id=run_agent.tenant_id,
        agent_name_snapshot=run_agent.name,
        title="API",
        last_activity_at=datetime.now(UTC),
    )
    db.add(conversation)
    await db.flush()
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=run_agent.id,
        context=unit_context(CALLER),
        source="start",
        input_preview="api",
    )
    await db.commit()
    request = dataclasses.replace(
        runtime_request(run, run_agent, conversation), connection_skipped=(item,)
    )

    async def operation() -> str:
        return "done"

    await agent_execution_runtime.run_owned_execution(request, operation)
    async with TestSession() as fresh:
        stored = await fresh.get(ConversationRun, run.id)
        assert stored is not None
        assert (stored.metadata_json or {})[requirements.SKIPPED_KEY] == [item]


def test_recording_keeps_one_entry_per_resource() -> None:
    run = ConversationRun(metadata_json={"other": 1})
    first = {"resource": {"type": "tool", "id": "a"}, "reason": "missing"}
    again = {"resource": {"type": "tool", "id": "a"}, "reason": "expired"}
    other = {"resource": {"type": "mcp_server", "id": "b"}, "reason": "transient"}
    requirements.record_skipped(run, [first])
    requirements.record_skipped(run, [again, other])
    assert run.metadata_json == {"other": 1, requirements.SKIPPED_KEY: [again, other]}
    requirements.record_skipped(run, [])
    assert (run.metadata_json or {})[requirements.SKIPPED_KEY] == [again, other]


# snapshot -----------------------------------------------------------------------------


def _skipped_item(subject: UUID, *, credential: UUID | None = None) -> dict[str, Any]:
    return requirements.requirement(
        reason="expired",
        resource_type="mcp_server",
        resource_id=uuid4(),
        resource_name="Confluence",
        subject_user_id=subject,
        requester_user_id=CALLER,
        connect_kind="oauth",
        required=False,
        tool_names=["search"],
        credential_id=credential or uuid4(),
    )


def test_the_snapshot_shows_the_skipped_tools_under_the_runs_last_answer() -> None:
    run_id = uuid4()
    mine = _skipped_item(CALLER)
    owners = _skipped_item(OWNER)
    run = ConversationRun(id=run_id, metadata_json={requirements.SKIPPED_KEY: [mine, owners]})
    links = [
        AgUiSnapshotMessageLink(message_id="q", physical_run_id=str(run_id)),
        AgUiSnapshotMessageLink(message_id="a1", physical_run_id=str(run_id)),
        AgUiSnapshotMessageLink(message_id="call", physical_run_id=str(run_id)),
        AgUiSnapshotMessageLink(message_id="a2", physical_run_id=str(run_id)),
        AgUiSnapshotMessageLink(
            message_id="child", physical_run_id=str(run_id), subagent_run_id="s"
        ),
    ]
    messages = [
        {"id": "q", "role": "user", "content": "hi"},
        {"id": "a1", "role": "assistant", "content": "looking"},
        {"id": "call", "role": "assistant", "content": None},
        {"id": "a2", "role": "assistant", "content": "answer"},
        {"id": "child", "role": "assistant", "content": "child answer"},
    ]
    ag_ui_snapshot._attach_connection_skipped(
        messages,
        links,
        ag_ui_snapshot._skipped_by_run({run_id: run}),
        unit_context(CALLER),
        can_view_config=False,
    )
    by_id = {link.message_id: link for link in links}
    assert [m for m, link in by_id.items() if link.connection_skipped] == ["a2"]
    shown = by_id["a2"].connection_skipped or []
    assert all("subject_user_id" not in item for item in shown)
    assert shown[0]["connect"]["credential_id"] == mine["connect"]["credential_id"]
    assert shown[1]["reason"] == "owner_repair" and "id" not in shown[1]["resource"]
    wire = by_id["a2"].model_dump(mode="json", by_alias=True)
    assert wire["connectionSkipped"] == shown
    assert "connectionSkipped" not in by_id["a1"].model_dump(mode="json", by_alias=True)


@pytest.mark.parametrize("mode", ["enforce", "off"])
async def test_a_protected_snapshot_keeps_the_skipped_tools_with_inspected_names(
    mode: Literal["enforce", "off"],
) -> None:
    """1-A26 (server part): the field survives the protected rebuild; its names are
    inspected like any other text there."""
    thread, user, answer = (f"aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeee{n:x}" for n in range(3))
    item = to_public_item("ops dispatcher@example.org")
    snapshot = AgUiSnapshot.model_validate(
        {
            "threadId": thread,
            "messages": [
                {"role": "user", "id": user, "content": "question"},
                {"role": "assistant", "id": answer, "content": "the answer"},
            ],
            "messageLinks": [
                {"messageId": user, "uiMessageId": user},
                {
                    "messageId": answer,
                    "uiMessageId": answer,
                    "parentMessageId": user,
                    "connectionSkipped": [item],
                },
            ],
        }
    )
    protected = await protect_snapshot(snapshot, GatePolicy(tenant_id=uuid4(), mode=mode))
    [shown] = protected.message_links[-1].connection_skipped or []
    assert (shown["reason"], shown["required"]) == ("expired", False)
    if mode == "enforce":
        assert "example.org" not in shown["resource"]["name"]
        assert shown["tool_names"] == ["search"]
    else:
        assert shown == item


def to_public_item(name: str) -> dict[str, Any]:
    item = requirements.requirement(
        reason="expired",
        resource_type="mcp_server",
        resource_id=uuid4(),
        resource_name=name,
        subject_user_id=CALLER,
        requester_user_id=CALLER,
        connect_kind="oauth",
        required=False,
        tool_names=["search"],
    )
    return requirements.to_public(item, viewer_user_id=CALLER, can_view_config=False)


async def test_a_server_with_one_required_tool_is_required(db: AsyncSession, card_on: None) -> None:
    """One MCP server is required when any of its links is."""
    agent = await shared_agent(db)
    server = await per_user_server(db, agent)
    optional = McpTool(server_id=server.id, name="optional-tool", input_schema={})
    db.add(optional)
    await db.flush()
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=optional.id, required=False))
    await db.execute(
        update(AgentMcpToolLink)
        .where(AgentMcpToolLink.mcp_tool_id != optional.id)
        .values(required=True)
    )
    await db.commit()
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"mcp_server:{server.id}")
    )
    with pytest.raises(AppError) as caught:
        await _build(db, agent, authz)
    assert caught.value.code == "credential_binding_required"


async def test_an_optional_mcp_on_a_refused_company_credential_is_left_out(
    db: AsyncSession, card_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A company credential has no one to reconnect it from a card, but the optional tool is
    still left out (1-1) and the answer still says it ran without it, with no button."""
    agent = await shared_agent(db)
    kept = await _with_required_tool(db, agent)
    server = await per_user_server(db, agent)
    company = Credential(
        id=uuid4(),
        user_id=None,
        org_id=None,
        tenant_id=TEST_TENANT_ID,
        scope="tenant",
        definition_key="http_bearer",
        name="company bearer",
        is_shared=False,
        is_system=True,
        status="active",
    )
    await tenant_encryption.seal(company, {"token": "company-token"}, db=db)
    db.add(company)
    server.credential_mode, server.credential_id = "shared", company.id
    await db.commit()

    async def usable(*_: object, **__: object) -> bool:
        return True

    async def refused(*_: object, **__: object) -> ResolvedMcpAuth:
        return ResolvedMcpAuth(credentials=None, headers={}, error="raw", status="auth_needed")

    monkeypatch.setattr(run_resolution, "company_credential_usable", usable)
    monkeypatch.setattr(run_resolution, "resolve_mcp_auth", refused)
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"mcp_server:{server.id}")
    )
    configs, skipped = await _build(db, agent, authz)
    assert _ids(configs) == {str(kept.id)}
    [item] = skipped
    assert (item["reason"], item["fixable_by"], item["required"]) == (
        "owner_repair",
        "owner",
        False,
    )
    assert item["connect"]["kind"] == "none"
    assert item["resource"] == {"type": "mcp_server", "id": str(server.id), "name": server.name}
    public = requirements.to_public(item, viewer_user_id=CALLER, can_view_config=False)
    assert public["connect"]["credential_id"] is None and "id" not in public["resource"]


async def test_a_resume_leaves_out_only_what_the_first_run_left_out(
    db: AsyncSession, card_on: None
) -> None:
    """A resume continues calls planned with the first run's tools: a tool the first run
    already started without stays out, but one it had fails as before instead of silently
    disappearing under a pending call."""
    agent = await shared_agent(db)
    await _with_required_tool(db, agent)
    optional = await per_user_tool(db, agent)
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{optional.id}"))
    with run_resolution.connections_strict(None):
        configs, first = await _build(db, agent, authz)
    assert str(optional.id) not in _ids(configs) and len(first) == 1
    left_out = requirements.left_out_of(first)
    assert left_out == {("tool", str(optional.id), str(CALLER))}
    assert (
        requirements.to_public(first[0], viewer_user_id=CALLER, can_view_config=False).get(
            requirements.LEFT_OUT_BY_KEY
        )
        is None
    )
    with run_resolution.connections_strict(left_out):
        configs, skipped = await _build(db, agent, authz)
    assert str(optional.id) not in _ids(configs) and skipped == first
    with run_resolution.connections_strict(frozenset()), pytest.raises(AppError) as caught:
        await _build(db, agent, authz)
    assert caught.value.code == "credential_binding_required"
    # The same tool left out by another run account (a fixed-identity child's owner) does
    # not let this run's own link go missing.
    elsewhere = {("tool", str(optional.id), str(OWNER))}
    with run_resolution.connections_strict(elsewhere), pytest.raises(AppError) as caught:
        await _build(db, agent, authz)
    assert caught.value.code == "credential_binding_required"


def test_one_resource_left_out_by_two_run_accounts_keeps_both() -> None:
    """A parent's caller and a fixed-identity child's owner both left one server out: the
    caller keeps the button for their own, and the public view drops the internal key."""
    server = uuid4()

    def item(account: UUID, fixable_by: str) -> dict[str, Any]:
        return {
            "resource": {"type": "mcp_server", "id": str(server)},
            "subject_user_id": str(account),
            requirements.LEFT_OUT_BY_KEY: str(account),
            "fixable_by": fixable_by,
            "connect": {},
        }

    mine, owners = item(CALLER, "me"), item(OWNER, "owner")
    assert requirements.merged([mine], [owners]) == [mine, owners]
    assert requirements.merged([mine], [dict(mine, reason="expired")]) == [
        dict(mine, reason="expired")
    ]
    public = requirements.to_public(mine, viewer_user_id=CALLER, can_view_config=True)
    assert requirements.LEFT_OUT_BY_KEY not in public


async def test_a_resume_reads_what_its_first_run_left_out(db: AsyncSession) -> None:
    from app.services.connection_resume import left_out_by, resume_left_out

    agent = await add_agent(db, owner=CALLER)
    conversation = Conversation(
        agent_id=agent.id,
        user_id=CALLER,
        org_id=agent.org_id,
        tenant_id=agent.tenant_id,
        agent_name_snapshot=agent.name,
        title="resume",
        last_activity_at=datetime.now(UTC),
    )
    db.add(conversation)
    await db.flush()

    async def run() -> ConversationRun:
        return await conversation_run_service.create_run(
            db,
            conversation_id=conversation.id,
            agent_id=agent.id,
            context=unit_context(CALLER),
            source="chat",
            input_preview="q",
        )

    first = await run()
    first.status, first.is_active = "interrupted", False
    await db.flush()
    second = await run()
    second.source = "resume"  # only the chain matters here
    first.metadata_json = {
        requirements.SKIPPED_KEY: [{"resource": {"type": "tool", "id": "t1"}, "reason": "missing"}]
    }
    second.parent_run_id = first.id
    await db.flush()
    assert await resume_left_out(db, second.id) == {("tool", "t1", None)}
    assert await resume_left_out(db, first.id) == frozenset()  # not a resume
    assert await left_out_by(db, first.id) == {("tool", "t1", None)}
    assert await left_out_by(db, second.id) == frozenset()
    second.parent_run_id = uuid4()  # a parent that cannot be found allows nothing
    assert await resume_left_out(db, second.id) == frozenset()
    elsewhere = Conversation(
        agent_id=agent.id,
        user_id=CALLER,
        org_id=agent.org_id,
        tenant_id=agent.tenant_id,
        agent_name_snapshot=agent.name,
        title="other",
        last_activity_at=datetime.now(UTC),
    )
    db.add(elsewhere)
    await db.flush()
    first.conversation_id = elsewhere.id  # a parent outside the conversation is not its chain
    second.parent_run_id = first.id
    await db.flush()
    assert await resume_left_out(db, second.id) == frozenset()


def test_a_transient_company_refresh_is_no_ones_to_fix() -> None:
    company = uuid4()
    item = requirements.from_mcp_auth(
        server_id=uuid4(),
        server_name="Confluence",
        credential_id=company,
        credential_user_id=None,
        definition_key="mcp_oauth2",
        requester_user_id=CALLER,
        transient=True,
        required=False,
    )
    assert item is not None and item["reason"] == "transient"
    public = requirements.to_public(item, viewer_user_id=CALLER, can_view_config=False)
    assert public["fixable_by"] == "owner" and public["connect"]["credential_id"] is None
    assert public["connect"]["kind"] == "none" and "definition_key" not in public["connect"]


async def test_a_protected_snapshot_accepts_any_row_id_of_a_skipped_tool() -> None:
    """Row ids are server ids: one a free identifier check would flag still loads."""
    colliding = "10a3d6b2-aa05-411a-b271-5945795e8229"
    thread, user, answer = (f"aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeee{n:x}" for n in range(3))
    item = requirements.to_public(
        requirements.requirement(
            reason="missing",
            resource_type="tool",
            resource_id=colliding,
            resource_name="search",
            subject_user_id=CALLER,
            requester_user_id=CALLER,
            connect_kind="binding",
            required=False,
            credential_id=colliding,
        ),
        viewer_user_id=CALLER,
        can_view_config=False,
    )
    item["connect"]["definition_key"] = "not-a-uuid"
    snapshot = AgUiSnapshot.model_validate(
        {
            "threadId": thread,
            "messages": [
                {"role": "user", "id": user, "content": "question"},
                {"role": "assistant", "id": answer, "content": "the answer"},
            ],
            "messageLinks": [
                {"messageId": user, "uiMessageId": user},
                {
                    "messageId": answer,
                    "uiMessageId": answer,
                    "parentMessageId": user,
                    "connectionSkipped": [item],
                },
            ],
        }
    )
    protected = await protect_snapshot(snapshot, GatePolicy(tenant_id=uuid4(), mode="enforce"))
    [shown] = protected.message_links[-1].connection_skipped or []
    assert shown["resource"]["id"] == colliding
    assert shown["connect"]["credential_id"] == colliding


def test_a_subagents_left_out_tools_join_the_run() -> None:
    from app.agent_runtime.runtime_config import AgentConfig

    parent = {"resource": {"type": "tool", "id": "p"}, "reason": "missing"}
    child = {"resource": {"type": "mcp_server", "id": "c"}, "reason": "expired"}
    plan = RuntimeAccessPlan(
        agent=None,  # type: ignore[arg-type]
        subject=None,  # type: ignore[arg-type]
        tool_links=(),
        mcp_tool_links=(),
        skill_links=(),
        sub_agent_links=(),
        connection_skipped=(parent,),
    )
    cfg = AgentConfig.__new__(AgentConfig)
    cfg.access_plan = plan
    cfg.add_connection_skipped([child, dict(parent)])
    assert cfg.connection_skipped == [parent, child]


def test_a_plan_with_requirements_is_still_hashable() -> None:
    plan = RuntimeAccessPlan(
        agent=None,  # type: ignore[arg-type]
        subject=None,  # type: ignore[arg-type]
        tool_links=(),
        mcp_tool_links=(),
        skill_links=(),
        sub_agent_links=(),
        required={("tool", uuid4()): False},
        connection_skipped=({"reason": "missing"},),
    )
    assert hash(plan) == hash(dataclasses.replace(plan, connection_skipped=()))
