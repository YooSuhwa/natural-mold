"""Tool approval modes (approval-modes-plan): the layer table, assembly, grants and the API.

Expected values are written out (never one function compared with another): the effective
table and the run assembly both call ``tool_modes.decide``, so each is pinned on its own.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_policy import (
    RuntimePolicyV1,
    ToolApprovalPolicyV1,
    resolve_runtime_policy,
)
from app.approvals import tool_modes
from app.approvals.tool_modes import Decision, ToolApprovalPlan, decide, grantable
from app.conditions import Clause, Condition, clause_holds
from app.guardrails.tool_risk import ToolRiskPolicy, actions_from_json, policy_from_actions
from app.models.agent import Agent
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_tool_grant import ConversationToolGrant
from app.models.tool import AgentToolLink, Tool
from app.tools.keys import ToolRef, ref_from_config, ref_of, resolve
from app.tools.risk import ToolRiskLevel
from app.tools.tiers import tool_tier
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, seed_agent

W, X, R = ToolRiskLevel.WRITE_INTERNAL, ToolRiskLevel.EXTERNAL_MUTATION, ToolRiskLevel.READ_ONLY
RULE = {"all": [{"source": "args", "path": "/to", "op": "ends_with", "value": "@corp.com"}]}


def _settings(**raw: Any) -> ToolApprovalPolicyV1:
    return ToolApprovalPolicyV1.model_validate(raw)


def _company(
    actions: dict[str, str] | None = None, always: frozenset[str] = frozenset()
) -> ToolRiskPolicy:
    return ToolRiskPolicy(actions_from_json(actions or {}), always)


RELAXED = {"write_internal": "approval_relaxable", "external_mutation": "approval_relaxable"}


@pytest.mark.parametrize(
    ("name", "level", "path", "settings", "company", "grants", "expected"),
    [
        ("mail", X, "chat", None, None, (), ("ask", "company_forced")),
        ("search", R, "chat", None, None, (), ("auto", "risk_default")),
        (
            "mail",
            X,
            "chat",
            {"tools": {"mail": {"mode": "never"}}},
            {"external_mutation": "block"},
            (),
            ("hidden", "company_block"),
        ),
        (
            "mail",
            X,
            "chat",
            {"tools": {"mail": {"mode": "never"}}},
            ("always", RELAXED),
            (),
            ("ask", "company_always"),
        ),
        (
            "mail",
            X,
            "chat",
            {"tools": {"mail": {"mode": "never"}}, "paths": {"chat": "auto"}},
            None,
            ("mail",),
            ("ask", "company_forced"),
        ),
        (
            "mail",
            X,
            "chat",
            {"tools": {"mail": {"mode": "never"}}},
            RELAXED,
            (),
            ("auto", "tool_never"),
        ),
        (
            "mail",
            X,
            "chat",
            {"tools": {"mail": {"mode": "when", "rule": RULE}}},
            RELAXED,
            (),
            ("when", "tool_when"),
        ),
        (
            "search",
            R,
            "chat",
            {"tools": {"search": {"mode": "always"}}},
            None,
            (),
            ("ask", "tool_always"),
        ),
        (
            "mail",
            X,
            "chat",
            {"tools": {"mail": {"mode": "always"}}, "paths": {"chat": "auto"}},
            RELAXED,
            ("mail",),
            ("ask", "tool_always"),
        ),
        ("mail", X, "chat", None, RELAXED, ("mail",), ("auto", "conversation_grant")),
        ("mail", X, "trigger", None, RELAXED, ("mail",), ("ask", "risk_default")),
        (
            "mail",
            X,
            "workflow",
            {"paths": {"workflow": "auto"}},
            RELAXED,
            (),
            ("auto", "agent_mode"),
        ),
        ("mail", X, "chat", {"paths": {"workflow": "auto"}}, RELAXED, (), ("ask", "risk_default")),
        ("mail", X, "chat", None, {"external_mutation": "allow"}, (), ("auto", "risk_default")),
    ],
)
def test_the_layer_table(
    name: str,
    level: ToolRiskLevel,
    path: str,
    settings: dict[str, Any] | None,
    company: Any,
    grants: tuple[str, ...],
    expected: tuple[str, str],
) -> None:
    if isinstance(company, tuple):
        policy: ToolRiskPolicy | None = _company(company[1], frozenset({name}))
    else:
        policy = _company(company) if company else None
    decision = decide(
        name,
        level,
        path,  # type: ignore[arg-type]
        settings=_settings(**settings) if settings else None,
        company=policy,
        grants=frozenset(grants),
    )
    assert (decision.kind, decision.layer) == expected


def test_an_ask_set_through_the_old_middleware_still_asks() -> None:
    decision = decide(
        "search", R, "chat", settings=None, company=None, legacy_always=frozenset({"search"})
    )
    assert decision == Decision("ask", "tool_always")


def test_what_a_conversation_may_allow() -> None:
    assert grantable(
        "note", W, settings=None, company=_company({"write_internal": "approval_relaxable"})
    )
    assert not grantable("mail", X, settings=None, company=None)
    assert grantable("mail", X, settings=None, company=_company(RELAXED))
    always = _settings(tools={"mail": {"mode": "always"}})
    assert not grantable("mail", X, settings=always, company=_company(RELAXED))
    assert not grantable("search", R, settings=None, company=None)


def test_rules_read_args_only_and_new_text_ops_hold() -> None:
    with pytest.raises(ValueError, match="args only"):
        ToolApprovalPolicyV1.model_validate(
            {
                "tools": {
                    "mail": {"mode": "when", "rule": {"all": [{"source": "input", "op": "exists"}]}}
                }
            }
        )
    with pytest.raises(ValueError, match="has a rule"):
        ToolApprovalPolicyV1.model_validate({"tools": {"mail": {"mode": "when"}}})
    ends = Clause(source="args", path="/to", op="ends_with", value="@corp.com")
    starts = Clause(source="args", path="/to", op="starts_with", value="kim")
    values = {"args": {"to": "kim@corp.com"}}
    assert clause_holds(ends, values) and clause_holds(starts, values)
    assert not clause_holds(ends, {"args": {"to": 3}})


def test_a_policy_without_tool_approval_keeps_its_hash() -> None:
    plain = resolve_runtime_policy({"version": 1})
    empty = resolve_runtime_policy({"version": 1, "tool_approval": {}})
    assert plain.policy_hash == empty.policy_hash
    set_ = RuntimePolicyV1.model_validate(
        {"version": 1, "tool_approval": {"paths": {"chat": "auto"}}}
    )
    assert resolve_runtime_policy(set_.model_dump(mode="json")).policy_hash != plain.policy_hash


class _Tool:
    def __init__(self, name: str, level: ToolRiskLevel) -> None:
        self.name = name
        self.metadata: dict[str, Any] = {"moldy_risk": {"risk_level": level.value}}


def test_apply_lifts_conditions_and_records_what_runs_unasked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    levels = {"mail": X, "note": W, "search": R}
    monkeypatch.setattr(
        tool_modes,
        "level_of",
        lambda tool: levels.get(tool if isinstance(tool, str) else tool.name, W),
    )
    plan = ToolApprovalPlan(
        "chat",
        settings=_settings(
            tools={"mail": {"mode": "when", "rule": RULE}, "search": {"mode": "always"}},
            paths={"chat": "auto"},
        ),
        company=_company(RELAXED),
    )
    interrupt_on = {
        "mail": {"allowed_decisions": ["approve", "reject"]},
        "note": {"allowed_decisions": ["approve", "reject"]},
        "ask_user": {"allowed_decisions": ["respond"]},
    }
    tools = [_Tool(name, level) for name, level in levels.items()]
    applied = tool_modes.apply(interrupt_on, tools, plan)  # type: ignore[arg-type]
    result = applied.interrupt_on or {}
    assert "note" not in result
    assert result["ask_user"] == {"allowed_decisions": ["respond"]}
    assert "search" in result and "도구 설정: 항상 묻기" in result["search"]["description"](
        {"name": "search", "args": {}}, None, None
    )
    when = result["mail"]["when"]
    assert when(SimpleNamespace(tool_call={"args": {"to": "lee@corp.com"}})) is True
    assert when(SimpleNamespace(tool_call={"args": {"to": "lee@other.com"}})) is False
    assert when(SimpleNamespace(tool_call={"args": None})) is False
    assert applied.auto_allowed == {
        "note": "agent_mode",
        "write_file": "agent_mode",
        "edit_file": "agent_mode",
        "execute": "agent_mode",
    }


def test_explicit_file_approval_accepts_a_boolean_interrupt() -> None:
    plan = ToolApprovalPlan("chat", settings=_settings(tools={"edit_file": {"mode": "always"}}))
    applied = tool_modes.apply({"edit_file": True}, [], plan)
    assert applied.interrupt_on is not None
    edit = applied.interrupt_on["edit_file"]
    assert edit["allowed_decisions"] == ["approve", "edit", "reject"]
    assert "승인이 필요합니다" in edit["description"]({"name": "edit_file"}, None, None)


def test_runs_with_relaxing_settings_take_the_ordinary_path() -> None:
    from app.agent_runtime.prepared_run_input_policy import is_legacy_fallback

    assert is_legacy_fallback("tool_approval")
    assert is_legacy_fallback("child:helper:tool_approval")
    trivial = ToolApprovalPlan("chat", settings=_settings())
    assert not trivial.relaxes
    assert ToolApprovalPlan("chat", grants=frozenset({"mail"})).relaxes
    assert not ToolApprovalPlan("trigger", grants=frozenset({"mail"})).relaxes


def test_company_policy_reads_relaxable_and_always_ask() -> None:
    policy = policy_from_actions({"external_mutation": "approval_relaxable"}, frozenset({"mail"}))
    assert policy is not None
    assert (policy.action("external_mutation"), policy.always_ask) == (
        "approval_relaxable",
        frozenset({"mail"}),
    )
    assert policy_from_actions(None, frozenset({"mail"})) is not None
    assert policy_from_actions(None) is None


async def _agent_with_mail(db: AsyncSession, settings: dict[str, Any] | None = None) -> Agent:
    _, _, agent = await seed_agent(db)
    tool = Tool(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        definition_key="http_request",
        name="send_mail",
        parameters={},
    )
    db.add(tool)
    await db.flush()
    db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id))
    if settings is not None:
        agent.runtime_policy = {"version": 1, "tool_approval": settings}
    await db.commit()
    return agent


@pytest.mark.asyncio
async def test_the_effective_table_shows_each_path(client: AsyncClient, db: AsyncSession) -> None:
    agent = await _agent_with_mail(db, {"paths": {"workflow": "auto"}})
    view = (await client.get(f"/api/agents/{agent.id}/tool-approval")).json()
    mail = next(tool for tool in view["tools"] if tool["name"] == "send_mail")
    assert mail["level"] == "external_mutation"
    cells = {
        cell["path"]: (cell["kind"], cell["layer"], cell["delivery"]) for cell in mail["cells"]
    }
    assert cells == {
        "chat": ("ask", "tier3_required", "card"),
        "trigger": ("refused", "tier3_unscheduled", "per_schedule"),
        "workflow": ("ask", "tier3_required", "wait"),
        "api": ("ask", "tier3_required", "per_deployment"),
    }
    assert mail["locked"] is True and mail["grantable"] is False
    assert view["settings"]["paths"]["workflow"] == "auto"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("settings", "narrow"),
    [
        (None, {"trigger", "workflow", "api"}),
        ({"paths": {"trigger": "auto"}}, {"trigger", "workflow", "api"}),
        ({"tools": {"builtin:edit_file": {"mode": "always"}}}, set()),
        ({"tools": {"builtin:edit_file": {"mode": "when", "rule": RULE}}}, set()),
    ],
    ids=["nothing-set", "automatic-below-the-company-cap", "always", "conditional"],
)
async def test_the_effective_table_says_where_new_files_do_not_ask(
    client: AsyncClient, db: AsyncSession, settings: Any, narrow: set[str]
) -> None:
    agent = await _agent_with_mail(db, settings)

    view = (await client.get(f"/api/agents/{agent.id}/tool-approval")).json()

    cells = {tool["name"]: tool["cells"] for tool in view["tools"]}
    assert {cell["kind"] for cell in cells["edit_file"]} == {"ask"}
    assert {cell["path"] for cell in cells["edit_file"] if cell["only_changes"]} == narrow
    assert not any(cell["only_changes"] for cell in cells["send_mail"])


async def _mail_key(client: AsyncClient, agent: Agent) -> str:
    view = (await client.get(f"/api/agents/{agent.id}/tool-approval")).json()
    return next(tool["key"] for tool in view["tools"] if tool["name"] == "send_mail")


async def _conversation(db: AsyncSession, agent: Agent) -> Conversation:
    from app.services import chat_service
    from tests.authz.unit_scope_fixture import unit_context

    conversation = await chat_service.create_conversation(
        db, agent.id, "t", context=unit_context(TEST_USER_ID)
    )
    await db.commit()
    return conversation


@pytest.mark.asyncio
async def test_a_grant_needs_a_lifted_cap_and_is_audited(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.routers import tool_approval as route

    agent = await _agent_with_mail(db)
    conversation = await _conversation(db, agent)
    url = f"/api/conversations/{conversation.id}/tool-grants"
    refused = await client.post(url, json={"tool": "send_mail"})
    assert (refused.status_code, refused.json()["error"]["code"]) == (422, "TOOL_GRANT_NOT_ALLOWED")

    async def relaxed(*_: Any) -> ToolRiskPolicy:
        return _company(RELAXED)

    monkeypatch.setattr(route, "resolve_tool_risk", relaxed)
    still_refused = await client.post(url, json={"tool": "send_mail"})
    assert still_refused.status_code == 422
    tool = (
        await db.scalars(
            sa.select(Tool).join(AgentToolLink).where(AgentToolLink.agent_id == agent.id)
        )
    ).one()
    tool.risk_tier = 2
    tool.risk_tier_fingerprint = tool_tier(tool).tool_fingerprint
    await db.commit()
    made = await client.post(url, json={"tool": "send_mail"})
    assert made.status_code == 201, made.text
    again = await client.post(url, json={"tool": "send_mail"})
    assert again.json()["id"] == made.json()["id"]
    key = await _mail_key(client, agent)
    assert key.startswith("tool:")
    assert [g["tool_name"] for g in (await client.get(url)).json()] == [key]
    assert (await client.post(url, json={"tool": key})).json()["id"] == made.json()["id"]
    unknown = await client.post(url, json={"tool": "not_a_tool"})
    assert unknown.status_code == 422
    revoked = await client.delete(f"{url}/send_mail")
    assert revoked.status_code == 204
    assert (await client.get(url)).json() == []
    actions = (
        (
            await db.execute(
                sa.select(AuditEvent.action).where(AuditEvent.target_id == str(conversation.id))
            )
        )
        .scalars()
        .all()
    )
    assert sorted(actions) == ["approval.grant_created", "approval.grant_revoked"]
    created = await db.scalar(
        sa.select(AuditEvent).where(AuditEvent.action == "approval.grant_created")
    )
    assert created is not None and created.event_metadata is not None
    assert (created.event_metadata["tool"], created.event_metadata["tool_key"]) == (
        "send_mail",
        key,
    )


@pytest.mark.asyncio
async def test_another_persons_conversation_is_404(client: AsyncClient, db: AsyncSession) -> None:
    agent = await _agent_with_mail(db)
    conversation = await _conversation(db, agent)
    conversation.user_id = uuid.uuid4()
    from app.models.user import User

    db.add(User(id=conversation.user_id, email=f"{conversation.user_id}@t.io", name="x"))
    await db.commit()
    url = f"/api/conversations/{conversation.id}/tool-grants"
    assert (await client.get(url)).status_code == 404
    assert (await client.post(url, json={"tool": "send_mail"})).status_code == 404


@pytest.mark.asyncio
async def test_changing_the_settings_revokes_the_grants(
    client: AsyncClient, db: AsyncSession
) -> None:
    agent = await _agent_with_mail(db)
    conversation = await _conversation(db, agent)
    db.add(
        ConversationToolGrant(
            conversation_id=conversation.id, tool_name="send_mail", granted_by=TEST_USER_ID
        )
    )
    await db.commit()
    detail = (await client.get(f"/api/agents/{agent.id}")).json()
    policy = {**detail["runtime_policy_effective"], "tool_approval": {"paths": {"chat": "auto"}}}
    saved = await client.put(f"/api/agents/{agent.id}", json={"runtime_policy": policy})
    assert saved.status_code == 200, saved.text
    row = await db.scalar(sa.select(ConversationToolGrant))
    assert row is not None
    await db.refresh(row)
    assert (row.revoked_at is not None, row.revoked_reason) == (True, "settings_changed")
    audit = await db.scalar(
        sa.select(AuditEvent).where(AuditEvent.action == "agent.tool_approval_updated")
    )
    assert audit is not None and audit.event_metadata is not None
    assert audit.event_metadata["grants_revoked"] == 1
    assert audit.event_metadata["before"] is None and audit.event_metadata["after"]


@pytest.mark.asyncio
async def test_a_risky_call_that_ran_unasked_is_audited(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[dict[str, Any]] = []

    async def fake_record(_db: Any, **kwargs: Any) -> None:
        recorded.append(kwargs)

    class _Session:
        async def __aenter__(self) -> _Session:
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        async def commit(self) -> None:
            return None

    monkeypatch.setattr("app.services.audit_service.record_event", fake_record)
    monkeypatch.setattr("app.database.tenant_session", lambda *_a, **_k: _Session())
    target = tool_modes.AuditTarget(
        TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID, "agent-1", "thread-1"
    )
    middleware = tool_modes.AutoAllowedAuditMiddleware({"note": "agent_mode"}, target)

    async def handler(_request: Any) -> str:
        return "ran"

    ran = await middleware.awrap_tool_call(SimpleNamespace(tool_call={"name": "note"}), handler)
    skipped = await middleware.awrap_tool_call(
        SimpleNamespace(tool_call={"name": "other"}), handler
    )
    assert (ran, skipped) == ("ran", "ran")
    assert [(r["action"], r["reason_code"], r["metadata"]["tool"]) for r in recorded] == [
        ("approval.auto_allowed", "agent_mode", "note")
    ]


def test_condition_model_is_the_workflow_one() -> None:
    from app.workflows.definition import Condition as WorkflowCondition

    assert WorkflowCondition is Condition


def test_a_run_pins_the_always_ask_list_with_the_actions() -> None:
    from app.guardrails.pinning import _from_snapshot, _snapshot

    policy = _company({"external_mutation": "approval_relaxable"}, frozenset({"send_mail"}))
    pinned = _from_snapshot(_snapshot(None, policy))
    assert pinned.tool_risk is not None
    assert pinned.tool_risk.always_ask == frozenset({"send_mail"})
    assert pinned.tool_risk.action("external_mutation") == "approval_relaxable"
    plain = _snapshot(None, _company({"external_mutation": "block"}))
    assert "always_ask_tools" not in plain


A = ToolRef("mcp:a", "search", "mcp_server:1")
B = ToolRef("mcp:b", "search", "mcp_server:2")


def test_a_key_names_one_tool_where_two_share_a_name() -> None:
    company = _company(RELAXED)
    by_key = _settings(tools={"mcp:a": {"mode": "never"}})
    assert decide(A, X, "chat", settings=by_key, company=company, ambiguous=True) == Decision(
        "auto", "tool_never"
    )
    assert decide(B, X, "chat", settings=by_key, company=company, ambiguous=True) == Decision(
        "ask", "risk_default"
    )
    never = _settings(tools={"search": {"mode": "never"}})
    for ref in (A, B):
        assert decide(ref, X, "chat", settings=never, company=company, ambiguous=True) == Decision(
            "ask", "risk_default"
        )
    assert decide(A, X, "chat", settings=never, company=company) == Decision("auto", "tool_never")
    always = _settings(tools={"search": {"mode": "always"}})
    for ref in (A, B):
        assert decide(ref, X, "chat", settings=always, company=company, ambiguous=True) == Decision(
            "ask", "tool_always"
        )
    both = _settings(tools={"search": {"mode": "always"}, "mcp:a": {"mode": "never"}})
    assert decide(A, X, "chat", settings=both, company=company, ambiguous=True).layer == (
        "tool_never"
    )


def test_grants_and_company_lists_match_by_key_or_unique_name() -> None:
    company = _company(RELAXED)
    keyed = frozenset({"mcp:a"})
    assert decide(A, X, "chat", settings=None, company=company, grants=keyed, ambiguous=True) == (
        Decision("auto", "conversation_grant")
    )
    assert decide(B, X, "chat", settings=None, company=company, grants=keyed, ambiguous=True) == (
        Decision("ask", "risk_default")
    )
    named = frozenset({"search"})
    assert decide(A, X, "chat", settings=None, company=company, grants=named).kind == "auto"
    assert decide(A, X, "chat", settings=None, company=company, grants=named, ambiguous=True) == (
        Decision("ask", "risk_default")
    )
    by_key = _company(RELAXED, frozenset({"mcp:b"}))
    assert decide(A, X, "chat", settings=None, company=by_key).layer == "risk_default"
    assert decide(B, X, "chat", settings=None, company=by_key).layer == "company_always"
    by_name = _company(RELAXED, frozenset({"search"}))
    assert {decide(ref, X, "chat", settings=None, company=by_name).layer for ref in (A, B)} == {
        "company_always"
    }


class _Keyed(_Tool):
    def __init__(self, name: str, ref: ToolRef) -> None:
        super().__init__(name, X)
        self.metadata["moldy_resource"] = {"key": ref.key, "name": ref.name, "server": ref.server}


def test_apply_reads_settings_by_key_for_tools_a_run_renamed() -> None:
    """Two servers expose ``search``; the run calls them ``srv_1_search`` / ``srv_2_search``."""
    tools = [_Keyed("srv_1_search", A), _Keyed("srv_2_search", B)]
    entry = {"allowed_decisions": ["approve", "reject"]}
    interrupt_on = {"srv_1_search": dict(entry), "srv_2_search": dict(entry)}
    plan = ToolApprovalPlan(
        "chat",
        settings=_settings(tools={"mcp:a": {"mode": "never"}, "mcp:b": {"mode": "always"}}),
        company=_company(RELAXED),
    )
    applied = tool_modes.apply(interrupt_on, tools, plan)  # type: ignore[arg-type]
    result = applied.interrupt_on or {}
    assert "srv_1_search" not in result and applied.auto_allowed["srv_1_search"] == "tool_never"
    assert "도구 설정: 항상 묻기" in result["srv_2_search"]["description"](
        {"name": "srv_2_search", "args": {}}, None, None
    )
    named = ToolApprovalPlan(
        "chat", settings=_settings(tools={"search": {"mode": "never"}}), company=_company(RELAXED)
    )
    kept = tool_modes.apply(interrupt_on, tools, named).interrupt_on or {}  # type: ignore[arg-type]
    assert {"srv_1_search", "srv_2_search"} <= set(kept)


def test_refs_come_from_the_tool_rows() -> None:
    tool_id, server_id = uuid.uuid4(), uuid.uuid4()
    mcp = {"definition_key": "mcp", "mcp_tool_id": tool_id, "mcp_server_id": server_id}
    assert ref_from_config(mcp, name="search") == ToolRef(
        f"mcp:{tool_id}", "search", f"mcp_server:{server_id}"
    )
    assert ref_from_config({"definition_key": "http_request", "tool_id": tool_id}, name="x") == (
        ToolRef(f"tool:{tool_id}", "x")
    )
    assert ref_from_config({"definition_key": "builtin:web_search", "tool_id": tool_id}, name="w")
    assert ref_from_config(
        {"definition_key": "builtin:web_search", "tool_id": tool_id}, name="web_search"
    ) == ToolRef("builtin:web_search", "web_search")
    assert ref_of("write_file") == ToolRef("builtin:write_file", "write_file")
    assert resolve([A, B], "mcp:b") == B
    assert resolve([A, B], "search") is None
    assert resolve([A], "search") == A
    assert resolve([A], "srv_1_search") is None


@pytest.mark.asyncio
async def test_the_view_keys_settings_and_reports_what_names_no_tool(
    client: AsyncClient, db: AsyncSession
) -> None:
    agent = await _agent_with_mail(
        db, {"tools": {"send_mail": {"mode": "always"}, "gone": {"mode": "never"}}}
    )
    view = (await client.get(f"/api/agents/{agent.id}/tool-approval")).json()
    mail = next(tool for tool in view["tools"] if tool["name"] == "send_mail")
    assert view["settings"]["tools"] == {mail["key"]: {"mode": "always"}}
    assert view["unresolved"] == ["gone"]


@pytest.mark.asyncio
async def test_a_grant_made_by_name_is_revoked_by_key(
    client: AsyncClient, db: AsyncSession
) -> None:
    agent = await _agent_with_mail(db)
    conversation = await _conversation(db, agent)
    db.add(
        ConversationToolGrant(
            conversation_id=conversation.id, tool_name="send_mail", granted_by=TEST_USER_ID
        )
    )
    await db.commit()
    key = await _mail_key(client, agent)
    url = f"/api/conversations/{conversation.id}/tool-grants"
    assert (await client.delete(f"{url}/{key}")).status_code == 204
    assert (await client.get(url)).json() == []


def _with_default(mode: str, layer: str = "tool", rule: Any = None, name: str = "mail") -> ToolRef:
    return ToolRef(
        "mcp:d", name, "mcp_server:1", default={"mode": mode, "rule": rule, "layer": layer}
    )


@pytest.mark.parametrize(
    ("ref", "level", "company", "kwargs", "expected"),
    [
        (_with_default("always"), R, None, {}, ("ask", "tool_default")),
        (_with_default("always"), R, None, {"root": False}, ("ask", "tool_default")),
        (_with_default("always", "server"), X, RELAXED, {}, ("ask", "server_default")),
        (_with_default("when", rule=RULE), X, RELAXED, {}, ("when", "tool_default")),
        (_with_default("when", rule=RULE), X, RELAXED, {"root": False}, ("when", "tool_default")),
        (_with_default("never"), X, RELAXED, {}, ("auto", "tool_default")),
        (_with_default("never", "server"), X, RELAXED, {}, ("auto", "server_default")),
        (_with_default("never"), X, RELAXED, {"root": False}, ("ask", "risk_default")),
        (_with_default("never"), X, None, {}, ("ask", "company_forced")),
        (
            _with_default("never"),
            X,
            {"external_mutation": "block"},
            {},
            ("hidden", "company_block"),
        ),
        (
            _with_default("always"),
            X,
            RELAXED,
            {"settings": {"tools": {"mcp:d": {"mode": "never"}}}},
            ("auto", "tool_never"),
        ),
        (
            _with_default("never"),
            X,
            RELAXED,
            {"settings": {"tools": {"mcp:d": {"mode": "always"}}}},
            ("ask", "tool_always"),
        ),
        (
            _with_default("always"),
            X,
            RELAXED,
            {"grants": frozenset({"mcp:d"})},
            ("auto", "conversation_grant"),
        ),
        (
            _with_default("always"),
            X,
            RELAXED,
            {"settings": {"paths": {"chat": "auto"}}},
            ("ask", "tool_default"),
        ),
        (
            _with_default("always"),
            X,
            RELAXED,
            {"settings": {"tools": {"mcp:d": {"mode": "never"}}}, "root": False},
            ("ask", "tool_default"),
        ),
        (_with_default("sometimes"), R, None, {}, ("ask", "tool_default")),
        (_with_default("when"), R, None, {}, ("ask", "tool_default")),
    ],
)
def test_the_tool_default_layer(
    ref: ToolRef,
    level: ToolRiskLevel,
    company: dict[str, str] | None,
    kwargs: dict[str, Any],
    expected: tuple[str, str],
) -> None:
    settings = kwargs.get("settings")
    decision = decide(
        ref,
        level,
        "chat",
        settings=_settings(**settings) if settings else None,
        company=_company(company) if company is not None else None,
        **{key: value for key, value in kwargs.items() if key != "settings"},
    )
    assert (decision.kind, decision.layer) == expected


def test_a_tool_default_beats_its_servers_and_leaves_plain_configs_alone() -> None:
    from app.tools.keys import default_config, resolved_default

    own, server = {"mode": "never"}, {"mode": "always"}
    assert resolved_default(own, server) == {"mode": "never", "rule": None, "layer": "tool"}
    assert resolved_default(None, server) == {"mode": "always", "rule": None, "layer": "server"}
    assert resolved_default({}, None) is None
    assert default_config(None, None) == {}
    assert default_config(None, {"mode": "when", "rule": RULE}) == {
        "approval_default": {"mode": "when", "rule": RULE, "layer": "server"}
    }
    tool_id, server_id = uuid.uuid4(), uuid.uuid4()
    config = {
        "definition_key": "mcp",
        "mcp_tool_id": tool_id,
        "mcp_server_id": server_id,
        **default_config(None, server),
    }
    ref = ref_from_config(config, name="send")
    assert ref.default == {"mode": "always", "rule": None, "layer": "server"}
    assert ref == ToolRef(f"mcp:{tool_id}", "send", f"mcp_server:{server_id}")
    registered = ref_from_config(
        {"definition_key": "http_request", "tool_id": tool_id, **default_config(own)}, name="x"
    )
    assert registered.default == {"mode": "never", "rule": None, "layer": "tool"}


class _Defaulted(_Tool):
    def __init__(self, name: str, level: ToolRiskLevel, mode: str, rule: Any = None) -> None:
        super().__init__(name, level)
        self.metadata["moldy_resource"] = {
            "key": f"mcp:{name}",
            "name": name,
            "server": None,
            "default": {"mode": mode, "rule": rule, "layer": "tool"},
        }


def test_a_child_agent_only_gains_asks_from_tool_defaults() -> None:
    entry = {"allowed_decisions": ["approve", "reject"]}
    tools = [
        _Defaulted("lookup", R, "always"),
        _Defaulted("mail", X, "never"),
        _Defaulted("post", X, "when", RULE),
        _Defaulted("note", W, "when", RULE),
        _Tool("plain", X),
    ]
    interrupt_on = {"mail": dict(entry), "post": dict(entry), "plain": dict(entry)}
    plan = ToolApprovalPlan(
        "chat",
        settings=_settings(tools={"mcp:lookup": {"mode": "never"}}, paths={"chat": "auto"}),
        company=_company({**RELAXED, "write_internal": "allow"}),
        defaults=True,
    )
    result = tool_modes.apply(interrupt_on, tools, plan, root=False).interrupt_on or {}
    assert "도구 기본값" in result["lookup"]["description"](
        {"name": "lookup", "args": {}}, None, None
    )
    assert result["mail"] == entry and result["post"] == entry and result["plain"] == entry
    when = result["note"]["when"]
    assert when(SimpleNamespace(tool_call={"args": {"to": "a@corp.com"}})) is True
    assert when(SimpleNamespace(tool_call={"args": {"to": "a@other.com"}})) is False
    rooted = tool_modes.apply(interrupt_on, tools, plan)
    assert "mail" not in (rooted.interrupt_on or {})
    assert rooted.auto_allowed["mail"] == "tool_default"


def test_runs_with_tool_defaults_take_the_ordinary_path() -> None:
    from app.agent_runtime.prepared_run_input_policy import is_legacy_fallback

    assert is_legacy_fallback("tool_default")
    assert is_legacy_fallback("child:helper:tool_default")
    assert tool_modes.has_default([{"approval_default": {"mode": "always"}}])
    assert not tool_modes.has_default([{"definition_key": "mcp"}, {"approval_default": None}])
    assert not tool_modes.has_default(None)
    plain = ToolApprovalPlan("chat")
    assert not plain.acts
    assert ToolApprovalPlan("chat", defaults=True).acts
    assert not ToolApprovalPlan("chat", defaults=True).relaxes


async def _mcp_tool(db: AsyncSession, agent: Agent | None = None) -> tuple[Any, Any]:
    from app.models.mcp_server import McpServer
    from app.models.mcp_tool import AgentMcpToolLink, McpTool

    server = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="Mail",
        transport="streamable_http",
        url="https://mcp.example.com",
    )
    db.add(server)
    await db.flush()
    tool = McpTool(
        server_id=server.id, name="send", enabled=True, input_schema={}, review_state="approved"
    )
    db.add(tool)
    await db.flush()
    if agent is not None:
        db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=tool.id))
    await db.commit()
    return server, tool


@pytest.mark.asyncio
async def test_a_tool_editor_sets_and_clears_the_default_and_the_table_follows(
    client: AsyncClient, db: AsyncSession
) -> None:
    agent = await _agent_with_mail(db)
    tool_id = (await db.scalars(sa.select(AgentToolLink.tool_id))).one()
    url = f"/api/tools/{tool_id}/approval-default"

    assert (await client.put(url, json={"default": {"mode": "when"}})).status_code == 422
    assert (await client.put(url, json={"default": {"mode": "never"}, "x": 1})).status_code == 422
    assert (await client.put(url, json={})).status_code == 422
    missing = f"/api/tools/{uuid.uuid4()}/approval-default"
    assert (await client.put(missing, json={"default": None})).status_code == 404

    set_ = await client.put(url, json={"default": {"mode": "when", "rule": RULE}})
    assert set_.status_code == 200, set_.text
    assert set_.json()["approval_default"]["mode"] == "when"
    view = (await client.get(f"/api/agents/{agent.id}/tool-approval")).json()
    mail = next(tool for tool in view["tools"] if tool["name"] == "send_mail")
    assert {cell["layer"] for cell in mail["cells"]} == {"tier3_required", "tier3_unscheduled"}

    again = await client.put(url, json={"default": {"mode": "always"}})
    assert again.json()["approval_default"] == {"mode": "always"}
    cleared = await client.put(url, json={"default": None})
    assert cleared.status_code == 200 and cleared.json()["approval_default"] is None
    assert (await client.get(f"/api/tools/{tool_id}")).json()["approval_default"] is None

    rows = (
        await db.scalars(
            sa.select(AuditEvent)
            .where(AuditEvent.action == "tool.approval_default_updated")
            .order_by(AuditEvent.created_at, AuditEvent.id)
        )
    ).all()
    metas = [row.event_metadata or {} for row in rows]
    changes = sorted((meta["before"] or "", meta["after"] or "") for meta in metas)
    assert changes == [("", "when"), ("always", ""), ("when", "always")]
    assert {(row.target_type, str(row.target_id), row.outcome) for row in rows} == {
        ("tool", str(tool_id), "success")
    }
    assert all(meta["scope"] == "tool" for meta in metas)
    assert "corp.com" not in str(metas)


@pytest.mark.asyncio
async def test_mcp_defaults_reach_the_agents_table_tool_before_server(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, agent = await seed_agent(db)
    server, tool = await _mcp_tool(db, agent)
    server_url = f"/api/mcp-servers/{server.id}/approval-default"
    tool_url = f"/api/mcp-servers/{server.id}/tools/{tool.id}/approval-default"

    async def layers() -> set[str]:
        view = (await client.get(f"/api/agents/{agent.id}/tool-approval")).json()
        send = next(item for item in view["tools"] if item["name"] == "send")
        return {cell["layer"] for cell in send["cells"]}

    from app.routers import tool_approval as route

    async def relaxed(*_: Any) -> ToolRiskPolicy:
        return _company(RELAXED)

    monkeypatch.setattr(route, "resolve_tool_risk", relaxed)
    assert (await client.put(server_url, json={"default": {"mode": "always"}})).status_code == 200
    assert await layers() == {"tier3_required", "tier3_unscheduled"}
    from app.tools.tiers import mcp_tier

    tool.risk_tier = 2
    tool.risk_tier_fingerprint = mcp_tier(tool, server).tool_fingerprint
    await db.commit()
    assert await layers() == {"server_default"}
    set_ = await client.put(tool_url, json={"default": {"mode": "when", "rule": RULE}})
    assert set_.status_code == 200, set_.text
    assert set_.json()["approval_default"]["mode"] == "when"
    assert await layers() == {"tool_default"}
    assert (await client.put(tool_url, json={"default": None})).json()["approval_default"] is None
    assert await layers() == {"server_default"}
    listed = (await client.get(f"/api/mcp-servers/{server.id}")).json()
    assert listed["approval_default"] == {"mode": "always"}

    other, foreign = await _mcp_tool(db)
    crossed = f"/api/mcp-servers/{server.id}/tools/{foreign.id}/approval-default"
    assert (await client.put(crossed, json={"default": {"mode": "always"}})).status_code == 404
    await db.refresh(foreign)
    assert foreign.approval_default is None and other.approval_default is None

    rows = (
        await db.scalars(
            sa.select(AuditEvent).where(AuditEvent.action == "tool.approval_default_updated")
        )
    ).all()
    metas = [row.event_metadata or {} for row in rows]
    by_scope = {(meta["scope"], meta["before"], meta["after"]) for meta in metas}
    assert by_scope == {
        ("mcp_server", None, "always"),
        ("mcp_tool", None, "when"),
        ("mcp_tool", "when", None),
    }
    assert {(row.target_type, str(row.target_id)) for row in rows} == {
        ("mcp_server", str(server.id))
    }
    assert {meta["tool"] for meta in metas if meta["scope"] == "mcp_tool"} == {"send"}


@pytest.mark.asyncio
async def test_someone_elses_tool_and_server_keep_their_defaults(
    client: AsyncClient, db: AsyncSession
) -> None:
    from tests.conftest import make_user

    other = await make_user(db)
    server, mcp_tool = await _mcp_tool(db)
    tool = Tool(
        user_id=other.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        definition_key="http_request",
        name="theirs",
        parameters={},
    )
    db.add(tool)
    server.user_id = other.id
    await db.commit()
    body = {"default": {"mode": "never"}}
    for url in (
        f"/api/tools/{tool.id}/approval-default",
        f"/api/mcp-servers/{server.id}/approval-default",
        f"/api/mcp-servers/{server.id}/tools/{mcp_tool.id}/approval-default",
    ):
        assert (await client.put(url, json=body)).status_code == 404, url
    for row in (tool, server, mcp_tool):
        await db.refresh(row)
        assert row.approval_default is None
    assert not (
        await db.scalars(
            sa.select(AuditEvent).where(AuditEvent.action == "tool.approval_default_updated")
        )
    ).all()


@pytest.mark.asyncio
async def test_only_approval_keys_are_changed(client: AsyncClient, db: AsyncSession):
    agent = await _agent_with_mail(db)
    key = await _mail_key(client, agent)
    url = f"/api/agents/{agent.id}/tool-approval"

    async def change(revision, *changes):
        return await client.patch(
            url, headers={"If-Match": f'"{revision}"'}, json={"changes": changes}
        )

    setting = {"key": key, "mode": "always"}
    first = await change(0, setting, {"key": "path:chat", "mode": "auto"})
    assert first.status_code == 200, first.text
    assert first.json()["revision"] == 1
    assert first.json()["settings"]["tools"][key] == {"mode": "always"}
    assert (await change(0, setting)).status_code == 412
    for invalid in [
        [setting, setting],
        [{"key": "invalid", "mode": "never"}],
        [{"key": key, "mode": "when"}],
        [{"key": key, "mode": "never"}],
    ]:
        assert (await change(1, *invalid)).status_code == 422
    assert (await change(1, {"key": key, "mode": None})).status_code == 200
    view = (await client.get(url)).json()
    assert view["revision"] == 2 and key not in view["settings"]["tools"]
    assert view["settings"]["paths"]["chat"] == "auto"
    await db.refresh(agent)
    assert agent.runtime_policy is None


@pytest.mark.asyncio
async def test_new_chat_only_and_full_save_sync(client: AsyncClient, db: AsyncSession):
    from app.schemas.conversation_scope import ConversationPolicyTarget
    from app.services.conversation_runtime_policy import ensure_conversation_runtime_policy
    from tests.authz.unit_scope_fixture import unit_context

    agent = await _agent_with_mail(db)

    async def open_chat(chat):
        _, _, policy = await ensure_conversation_runtime_policy(
            db, ConversationPolicyTarget(chat.id, unit_context(TEST_USER_ID))
        )
        await db.commit()
        return policy

    old = await _conversation(db, agent)
    baseline = await open_chat(old)
    url = f"/api/agents/{agent.id}"
    changed = await client.patch(
        url + "/tool-approval",
        headers={"If-Match": '"0"'},
        json={"changes": [{"key": "path:chat", "mode": "auto"}]},
    )
    assert changed.status_code == 200
    new = await _conversation(db, agent)
    current = await open_chat(new)
    assert current.source == baseline.source == "legacy_compat"
    assert current.effective.tool_approval
    assert current.effective.tool_approval.paths.chat == "auto"
    assert current.effective.model_copy(update={"tool_approval": None}) == baseline.effective
    assert await open_chat(old) == baseline and await open_chat(new) == current
    detail = (await client.get(url)).json()
    policy = {**detail["runtime_policy_effective"], "tool_approval": {"paths": {"trigger": "auto"}}}
    assert (await client.put(url, json={"runtime_policy": policy})).status_code == 200
    applied = (await client.get(url + "/tool-approval")).json()
    assert applied["revision"] == 2
    assert applied["settings"]["paths"]["trigger"] == "auto"
    assert applied["settings"]["paths"]["chat"] == "auto"


async def test_chat_can_require_explicit_pdf_approval(client, db, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "artifact_revisions", True)
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    agent = await _agent_with_mail(db)
    url = f"/api/agents/{agent.id}/tool-approval"
    key = "builtin:export_saved_pdf"
    view = (await client.get(url)).json()
    assert any(t["key"] == key for t in view["tools"])
    response = await client.patch(
        url, headers={"If-Match": '"0"'}, json={"changes": [{"key": key, "mode": "always"}]}
    )
    assert response.status_code == 200
    assert response.json()["settings"]["tools"][key] == {"mode": "always"}
