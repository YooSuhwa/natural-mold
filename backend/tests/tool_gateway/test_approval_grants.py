"""A human decides independently for each call in the original card."""

from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import recording, service
from app.exceptions import AppError
from app.models import ApprovalGrant, OrganizationMember
from app.tool_gateway.approval_targets import ApprovalTarget, public_destination
from tests.authz.g03_support import seed_conversation
from tests.test_approval_requests import _interrupted_run, _record


def card() -> dict[str, Any]:
    return {
        "action_requests": [
            {"name": "send", "tool_call_id": "first", "args": {"count": 5}},
            {"name": "send", "tool_call_id": "second", "args": {"count": 3}},
        ],
        "review_configs": [
            {
                "action_name": "send",
                "allowed_decisions": ["approve", "edit", "reject"],
                "approval_target": ApprovalTarget(
                    "builtin:send", 3, "a" * 64, "b" * 64, "profile", "d" * 64
                ).identity(),
            }
            for _ in range(2)
        ],
    }


async def test_individual_grants_record_only_the_fingerprint_of_edited_values(
    db: AsyncSession,
) -> None:
    run = await _interrupted_run(db, await seed_conversation(db))
    [request] = await _record(db, run, service.PendingInterrupt("card", card()))
    await recording.claim_resume(
        db,
        parent_run_id=run.id,
        responses={
            "card": {
                "decisions": [
                    {"type": "edit", "edited_action": {"name": "send", "args": {"count": 7}}},
                    {"type": "reject"},
                ]
            }
        },
        actor_id=run.user_id,
        resumed_run_id=run.id,
    )
    first, second = await db.scalars(
        select(ApprovalGrant)
        .where(ApprovalGrant.approval_request_id == request.id)
        .order_by(ApprovalGrant.action_index)
    )
    assert (first.tool_call_id, first.status, first.risk_tier) == ("first", "edited", 3)
    assert first.args_digest == service.digest({"count": 7})
    assert first.connection_ref == "profile" and first.destination_fingerprint == "b" * 64
    assert (second.tool_call_id, second.status) == ("second", "rejected")
    assert second.args_digest == service.digest({"count": 3})


async def test_decider_is_still_the_intended_active_member(db: AsyncSession) -> None:
    run = await _interrupted_run(db, await seed_conversation(db))
    [request] = await _record(db, run, service.PendingInterrupt("card", card()))
    approvals = {"card": ["approve", "reject"]}
    with pytest.raises(service.ApprovalStale):
        await service.claim(db, service.Claim(run.id, approvals, "chat", uuid4()))
    await db.execute(
        update(OrganizationMember)
        .where(OrganizationMember.user_id == run.user_id, OrganizationMember.org_id == run.org_id)
        .values(status="suspended")
    )
    with pytest.raises(AppError):
        await service.claim(db, service.Claim(run.id, approvals, "chat", run.user_id))
    await db.refresh(request)
    assert request.status == "pending"


async def test_expiry_closes_each_unanswered_grant(db: AsyncSession) -> None:
    run = await _interrupted_run(db, await seed_conversation(db))
    [request] = await _record(db, run, service.PendingInterrupt("card", card()))
    request.expires_at = service.now() - timedelta(minutes=1)
    await db.flush()
    await service.claim(db, service.Claim(run.id, {"card": []}, "expiry", None))
    grants = await db.scalars(select(ApprovalGrant.status))
    assert list(grants) == ["expired", "expired"]


def test_approval_card_shows_origin_without_private_path_or_query() -> None:
    assert public_destination("https://user@sample.test:8080/a?private=b") == (
        "https://sample.test:8080"
    )
    assert public_destination("file:///private") is None


async def test_a_carried_card_keeps_its_grants_in_the_same_transaction(db: AsyncSession) -> None:
    from app.models import ApprovalRequest, ConversationRun

    parent = await _interrupted_run(db, await seed_conversation(db))
    pending = service.PendingInterrupt("sibling", card())
    [request] = await _record(db, parent, pending)
    resumed = ConversationRun(
        conversation_id=parent.conversation_id,
        agent_id=parent.agent_id,
        user_id=parent.user_id,
        org_id=parent.org_id,
        tenant_id=parent.tenant_id,
        source="resume",
        run_source=parent.run_source,
        parent_run_id=parent.id,
        status="interrupted",
        is_active=False,
    )
    db.add(resumed)
    await db.commit()
    grants = select(ApprovalGrant.run_id).where(ApprovalGrant.approval_request_id == request.id)
    card_run = select(ApprovalRequest.run_id).where(ApprovalRequest.id == request.id)
    changed = card()
    changed["action_requests"][1]["args"]["count"] = 8
    await service.carry_pending(
        db,
        resumed,
        [service.PendingInterrupt(pending.interrupt_id, changed)],
        source=request.source,
    )
    assert await db.scalar(card_run) == parent.id and set(await db.scalars(grants)) == {parent.id}
    async with db.begin_nested() as transfer:
        await service.carry_pending(db, resumed, [pending], source=request.source)
        assert await db.scalar(card_run) == resumed.id
        assert list(await db.scalars(grants)) == [resumed.id, resumed.id]
        await transfer.rollback()
    assert await db.scalar(card_run) == parent.id and set(await db.scalars(grants)) == {parent.id}


async def test_the_card_and_audit_expose_only_the_selected_account_and_public_origin(
    db: AsyncSession,
) -> None:
    from app.authz.audit_actions import APPROVAL_REQUESTED
    from app.models import AuditEvent, Tool
    from app.observability.otlp import trace_id_of
    from app.tool_gateway.approval_targets import Subject, current_target
    from tests.authz.f05_support import bind, secret

    run = await _interrupted_run(db, await seed_conversation(db))
    assert run.tenant_id and run.org_id
    account = await secret(db, run.user_id, "synthetic-material")
    account.name = "Test account"
    registered = Tool(
        user_id=run.user_id,
        tenant_id=run.tenant_id,
        org_id=run.org_id,
        name="send",
        definition_key="http_request",
        credential_mode="per_user",
        credential_definition_key="http_bearer",
        parameters={"url": "https://notes.example/private?key=redacted", "method": "POST"},
    )
    db.add(registered)
    await db.flush()
    await bind(db, run.user_id, "tool", registered.id, account)
    scope = Subject(run.tenant_id, run.org_id, run.user_id)
    key = f"tool:{registered.id}"
    target, _ = await current_target(db, scope, key, {"count": 1})
    assert target.display() == {
        "tool_label": "send",
        "account_label": "Test account",
        "destination": "https://notes.example",
    }
    assert target.connection_ref == str(account.id)
    assert (
        target.connection_revision and account.connection_revision not in target.connection_revision
    )
    payload = {
        "action_requests": [
            {"name": "send", "args": {"count": 1}, "tool_call_id": "unique", **target.display()}
        ],
        "review_configs": [
            {
                "action_name": "send",
                "allowed_decisions": ["approve", "reject"],
                "approval_target": target.identity(),
            }
        ],
    }
    [request] = await _record(db, run, service.PendingInterrupt("card", payload))
    assert request.actions[0]["account_label"] == account.name
    assert request.actions[0]["destination"] == "https://notes.example"
    assert "connection_ref" not in request.actions[0]
    audit = await db.scalar(
        select(AuditEvent).filter_by(
            target_id=str(request.id),
            action=APPROVAL_REQUESTED,
        )
    )
    assert audit and audit.trace_id == trace_id_of(str(run.id))
    assert "synthetic-material" not in str(audit.event_metadata)
    assert "redacted" not in str(audit.event_metadata)


@pytest.mark.parametrize("kind", ["tool", "mcp"])
async def test_a_tool_called_by_a_key_is_reviewed_under_its_registered_name(
    db: AsyncSession, kind: str
) -> None:
    from app.agent_runtime.ag_ui_v1_interrupt_payload import interrupt_fields
    from app.authz.audit_actions import APPROVAL_REQUESTED
    from app.models import AuditEvent, McpServer, McpTool, Tool
    from app.tool_gateway.approval_targets import Subject, current_target
    from app.tool_gateway.names import call_name

    run = await _interrupted_run(db, await seed_conversation(db))
    assert run.tenant_id and run.org_id
    owner = {"user_id": run.user_id, "tenant_id": run.tenant_id, "org_id": run.org_id}
    if kind == "tool":
        row: Tool | McpTool = Tool(
            **owner,
            name="상담\u202e 일정\u200b 조회",
            definition_key="http_request",
            parameters={"url": "https://desk.example", "method": "GET"},
        )
    else:
        server = McpServer(
            **owner, name="상담", transport="streamable_http", url="https://desk.example/mcp"
        )
        db.add(server)
        await db.flush()
        row = McpTool(server_id=server.id, name="상담\u202e 일정\u200b 조회")
    db.add(row)
    await db.flush()
    key = f"{kind}:{row.id}"
    name = call_name(row.name, kind, key, set())
    assert "상담" not in name

    target, _ = await current_target(db, Subject(run.tenant_id, run.org_id, run.user_id), key, {})
    assert target.display()["tool_label"] == "상담 일정 조회"
    assert "상담 일정 조회" not in str(target.identity())
    payload = {
        "action_requests": [{"name": name, "args": {}, "tool_call_id": "one", **target.display()}],
        "review_configs": [
            {
                "action_name": name,
                "allowed_decisions": ["approve", "reject"],
                "approval_target": target.identity(),
            }
        ],
    }
    shown = interrupt_fields(payload)
    [chat] = shown["metadata"]["moldy"]["action_requests"]
    assert (chat["name"], chat["tool_label"]) == (name, "상담 일정 조회")
    assert "상담 일정 조회" in shown["message"] and name not in shown["message"]
    [request] = await _record(db, run, service.PendingInterrupt("card", payload))
    assert (request.actions[0]["name"], request.actions[0]["tool_label"]) == (
        name,
        "상담 일정 조회",
    )
    audit = await db.scalar(
        select(AuditEvent).filter_by(target_id=str(request.id), action=APPROVAL_REQUESTED)
    )
    assert audit and audit.target_name_snapshot == "상담 일정 조회" and audit.event_metadata
    assert audit.event_metadata["tools"] == [
        {"name": name, "tool_label": "상담 일정 조회", "destination": "https://desk.example"}
    ]


def test_a_name_that_shows_nothing_gives_way_to_the_call_name() -> None:
    from app.tool_gateway.approval_targets import _shown_name

    for blank in ("\u3164", "\uffa0\u115f", "\u1160 \u2800", "\ufe0f", "\u200b\u034f"):
        assert _shown_name(blank) is None
    assert _shown_name("상담\u3164조회\u2800") == "상담 조회"
    assert _shown_name("🗓\ufe0f 일정") == "🗓\ufe0f 일정"


async def test_delegation_is_bound_to_the_specific_child_under_the_current_policy(
    db: AsyncSession,
) -> None:
    from app.models import Agent
    from app.tool_gateway.approval_targets import Subject, current_target

    conversation = await seed_conversation(db)
    actor = Subject(conversation.tenant_id, conversation.org_id, conversation.user_id)
    agent = await db.get_one(Agent, conversation.agent_id)
    key = f"agent:{agent.id}"
    current, policy = await current_target(db, actor, key, {"subagent_type": agent.name})
    assert policy and not policy.preapproved
    assert current.resource_key == key and current.definition_fingerprint
    wrong_scope = Subject(uuid4(), conversation.org_id, conversation.user_id)
    _, outside = await current_target(db, wrong_scope, key, {})
    assert outside is None
    agent.name = "Updated delegate"
    await db.flush()
    updated, _ = await current_target(db, actor, key, {"subagent_type": agent.name})
    assert updated.definition_fingerprint != current.definition_fingerprint


async def test_expiry_begins_at_the_exact_card_deadline_for_every_pending_call(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened = service.now()
    monkeypatch.setattr(service, "now", lambda: opened)
    run = await _interrupted_run(db, await seed_conversation(db))
    [request] = await _record(db, run, service.PendingInterrupt("card", card()))
    deadline = opened + timedelta(hours=24)
    assert service.aware(request.expires_at) == deadline
    query = select(ApprovalGrant).where(ApprovalGrant.approval_request_id == request.id)
    grants = list(await db.scalars(query))
    assert {grant.tool_call_id for grant in grants} == {"first", "second"}
    assert all(service.aware(grant.expires_at) == deadline for grant in grants)

    monkeypatch.setattr(service, "now", lambda: deadline)
    with pytest.raises(service.ApprovalStale) as stale:
        await service.claim(
            db, service.Claim(run.id, {"card": ["approve", "approve"]}, "inbox", run.user_id)
        )
    assert stale.value.status == "expired"
    await service.claim(db, service.Claim(run.id, {"card": []}, "expiry", None))
    for grant in grants:
        await db.refresh(grant)
        assert grant.status == "expired" and grant.consumed_at is None
