"""New companies can review detections without changing existing policy choices."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate.policy import current_web_ingress_policy
from app.guardrails.policy import SETTINGS_KEY as TEMPLATE_KEY
from app.guardrails.policy import resolve
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Tenant
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.platform_tenant_creation_fixture import (
    PlatformTenantCreationCase,
    creation_payload,
)
from tests.authz.platform_tenant_creation_fixture import (
    platform_tenant_creation_case as platform_tenant_creation_case,
)
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversation_gate_web_input_shapes import _endpoint
from tests.test_conversation_gate_web_input_shapes import draft as draft
from tests.test_guardrail_middleware import SECRET, _model, _run, _stored

EMAIL = "reviewer@example.invalid"


async def test_default_stops_a_synthetic_key_before_the_model_and_respects_company_off(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.authz.d04_support import seed_scope

    await seed_scope(db)
    company = await db.get_one(Tenant, TEST_TENANT_ID)
    rules = await resolve(db, company.id, None, "standard")
    assert rules and rules.template == "builtin:kr-minimum"
    model = _model(AIMessage(content="실행되면 안 됩니다."))
    agent, config, _ = await _run(model, "API 키 " + SECRET, rules=rules)
    assert not model.seen
    reply = (await _stored(agent, config))[-1]
    assert SECRET not in str(reply.content) and "모델에 보내지 않았습니다" in str(reply.content)
    company.settings = {**company.settings, TEMPLATE_KEY: {"mode": "off"}}
    await db.flush()
    assert await resolve(db, company.id, None, "standard") is None
    company.settings = {}
    await db.flush()
    monkeypatch.setattr(settings, "guardrail_default_template", "")
    assert await resolve(db, company.id, None, "standard") is None


@pytest.mark.parametrize("label", ["비밀번호", "password", "API 키"])
async def test_explicit_dummy_value_is_not_sent_to_the_model(db: AsyncSession, label: str) -> None:
    from app.guardrails.detectors import mask_secret_spans
    from tests.authz.d04_support import seed_scope

    await seed_scope(db)
    synthetic = "demo-1234"
    text = f"{label}: {synthetic}"
    rules = await resolve(db, TEST_TENANT_ID, None, "standard")
    assert rules and rules.template == "builtin:kr-minimum"
    model = _model(AIMessage(content="요청을 받았습니다."))
    await _run(model, text, rules=rules)
    assert not model.seen
    assert synthetic not in mask_secret_spans(text)
    assert mask_secret_spans(f"{label}=demo$-1234!") == f"{label}=[비밀값]"
    question = f"{label} 변경 방법을 설명해 주세요."
    assert mask_secret_spans(question) == question


@pytest.mark.parametrize("field", ["password", "api_key", "비밀번호"])
async def test_named_tool_secrets_are_blocked_without_treating_the_same_plain_value_as_secret(
    field: str,
) -> None:
    from langchain_core.messages import ToolMessage
    from langchain_core.tools import tool

    from app.guardrails.rules import BUILTIN_TEMPLATES

    accepted: list[dict[str, str]] = []

    @tool
    def deliver(data: dict[str, str]) -> str:
        """Save an item of test data."""
        accepted.append(data)
        return "ok"

    content = "demo-1234"
    model = _model(
        AIMessage(
            content=[
                {
                    "type": "tool_use",
                    "id": "first",
                    "name": "deliver",
                    "input": {"data": {field: content}},
                }
            ],
            tool_calls=[
                {
                    "name": "deliver",
                    "args": {"data": {field: content}},
                    "id": "first",
                    "type": "tool_call",
                },
            ],
        ),
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "deliver",
                    "args": {"data": {"note": content}},
                    "id": "second",
                    "type": "tool_call",
                },
            ],
        ),
        AIMessage(content="전달했습니다."),
    )
    agent, config, _ = await _run(
        model, "가상 메모를 남겨 주세요.", rules=BUILTIN_TEMPLATES["kr-minimum"], tools=[deliver]
    )
    assert accepted == [{"note": content}]
    messages = await _stored(agent, config)
    first = next(m for m in messages if isinstance(m, ToolMessage) and m.tool_call_id == "first")
    assert first.status == "error" and content not in first.content
    attempted = next(m for m in messages if isinstance(m, AIMessage) and m.tool_calls)
    assert content not in str(attempted.content) and content not in str(attempted.tool_calls)


@pytest.mark.usefixtures("legacy_run_executor")
@pytest.mark.parametrize("route", ["wait", "stream", "openai", "webhook"])
async def test_default_reports_blocked_before_accepting_an_unattended_input(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    from app.models.agent_api import AgentApiRun
    from app.models.workflow import WorkflowRun
    from tests.conftest import TestSession
    from tests.test_agent_runtime_public_api import _seed_deployed_agent_with_key
    from tests.test_workflow_runs import _published
    from tests.test_workflow_starts import _webhook

    monkeypatch.setattr("app.database.async_session", TestSession)
    if route == "webhook":
        workflow, _ = await _published(client, db)
        hook = await _webhook(client, workflow)
        token = hook["token"]
        url = f"/hooks/workflows/{hook['public_id']}/runs"
        payload = {"inputs": {"inquiry": SECRET}}
    else:

        async def answer(*args: object, **kwargs: object) -> str:
            return "가상 응답"

        async def stream(*args: object, **kwargs: object):
            yield 'event: content_delta\ndata: {"content":"ok"}\n\n'

        monkeypatch.setattr("app.agent_api.runtime_service.execute_agent_invoke", answer)
        monkeypatch.setattr("app.agent_api.runtime_service.execute_agent_stream", stream)
        _, deployment, _, token = await _seed_deployed_agent_with_key(db)
        messages = [{"role": "user", "content": SECRET}]
        if route == "openai":
            url = "/v1/chat/completions"
            payload = {"model": deployment.public_id, "messages": messages, "stream": True}
        else:
            url = f"/v1/runs/{route}"
            payload = {"agent_id": deployment.public_id, "input": {"messages": messages}}
    headers = {"Authorization": f"Bearer {token}"}
    refused = await client.post(url, json=payload, headers=headers)
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "guardrail_blocked" and SECRET not in refused.text
    assert await db.scalar(select(AgentApiRun.id)) is None
    assert await db.scalar(select(WorkflowRun.id)) is None
    company = await db.get_one(Tenant, TEST_TENANT_ID)
    company.settings = {**company.settings, TEMPLATE_KEY: {"mode": "off"}}
    await db.commit()
    allowed = await client.post(url, json=payload, headers=headers)
    assert allowed.status_code == (202 if route == "webhook" else 200)


async def test_platform_company_starts_published_without_display_restrictions(
    platform_tenant_creation_case: PlatformTenantCreationCase,
) -> None:
    case = platform_tenant_creation_case
    created = await case.client.post(
        "/api/admin/tenants", json=creation_payload(), headers=case.headers()
    )
    assert created.status_code == 201, created.text
    tenant = await case.db.get_one(Tenant, UUID(created.json()["tenant"]["id"]))
    assert tenant.settings[WEB_PUBLISHED_KEY] is True
    gate = tenant.settings[SETTINGS_KEY]
    assert isinstance(gate, dict)
    assert gate["web_mode"] == "observe"
    assert gate["display_restriction"] == "none"


@pytest.mark.usefixtures("detached_reader")
async def test_first_observation_and_only_the_sender_can_review_it(
    db: AsyncSession, client: AsyncClient, draft: Conversation
) -> None:
    from app.conversation_gate.policy import new_company_gate_settings
    from app.models.gate_feedback import GateFeedback

    tenant = await db.get_one(Tenant, draft.tenant_id)
    tenant.settings = {**tenant.settings, **new_company_gate_settings()}
    await db.commit()
    policy = await current_web_ingress_policy(db, draft.tenant_id)
    assert policy.mode == "observe" and not policy.project_output and not policy.text_only_model
    command = ag_ui_run_input(
        draft.id, runId="first", messages=[{"id": "message", "role": "user", "content": EMAIL}]
    )
    sent = await client.post(_endpoint(draft.id), json=command)
    assert sent.status_code == 200, sent.text
    row = await db.scalar(select(ConversationRunInput).filter_by(conversation_id=draft.id))
    assert row and EMAIL in str(row.input_payload)
    audit = await db.scalar(select(AuditEvent).filter_by(action="conversation.message_send"))
    assert (
        audit and audit.event_metadata and audit.event_metadata["observed_counts"] == {"EMAIL": 1}
    )
    assert audit.request_id and UUID(audit.request_id).version == 4
    assert audit.request_id != str(row.id)
    path = f"/api/conversations/{draft.id}/gate-feedback"
    assert (await client.get(path)).json()["items"] == []
    payload = {"audit_event_id": str(audit.id), "entity": "EMAIL", "correct": True}
    assert (await client.post(path, json=payload)).status_code == 404
    opt_in = await client.patch("/api/me/settings", json={"values": {"chat.gate_review": True}})
    assert opt_in.status_code == 200, opt_in.text
    review = await client.get(path)
    assert review.status_code == 200, review.text
    assert EMAIL not in review.text
    [item] = review.json()["items"]
    assert item["message_id"] == str(row.id) and item["entity"] == "EMAIL"
    assert item["audit_event_id"] == str(audit.id) and item["correct"] is None
    for changed in ({"audit_event_id": str(uuid4())}, {"entity": "PERSON"}):
        denied = await client.post(path, json={**payload, **changed})
        assert denied.status_code == 404
    invalid = await client.post(path, json={**payload, "correct": "yes"})
    assert invalid.status_code == 422
    for malformed in ({}, {"If-Match": "*"}, {"If-Match": '"not-a-version"'}):
        refused = await client.post(path, json=payload, headers=malformed)
        assert refused.status_code == 409, refused.text
        assert refused.json()["error"]["code"] == "stale_version"
    assert await db.scalar(select(GateFeedback)) is None
    for choice in (False, True):
        previous = {"If-Match": f'"{item["updated_at"]}"'}
        saved = await client.post(path, json={**payload, "correct": choice}, headers=previous)
        assert saved.status_code == 204, saved.text
        stale = await client.post(path, json={**payload, "correct": not choice}, headers=previous)
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_version"
        [item] = (await client.get(path)).json()["items"]
        assert item["correct"] is choice
        assert saved.headers["etag"] == f'"{item["updated_at"].replace("Z", "+00:00")}"'
    [feedback] = (await db.scalars(select(GateFeedback))).all()
    assert (
        feedback.correct
        and feedback.tenant_id == draft.tenant_id
        and feedback.user_id == draft.user_id
    )
    assert (
        feedback.audit_event_id == audit.id
        and feedback.entity == "EMAIL"
        and EMAIL not in str(vars(feedback))
    )
    audits = (
        await db.scalars(
            select(AuditEvent)
            .where(AuditEvent.action == "conversation.gate_feedback")
            .order_by(AuditEvent.created_at)
        )
    ).all()
    assert [entry.event_metadata for entry in audits] == [
        {"operation": "create"},
        {"operation": "update"},
    ]
    for entry in audits:
        assert entry.tenant_id == draft.tenant_id and entry.org_id == draft.org_id
        assert (
            entry.actor_user_id
            == entry.owner_user_id
            == entry.target_owner_user_id
            == draft.user_id
        )
        assert entry.target_type == "gate_feedback" and entry.target_id == str(feedback.id)
        assert entry.outcome == "success" and EMAIL not in str(vars(entry))
    reviewed = await client.get(path)
    assert reviewed.json()["items"][0]["correct"] is True
    opt_out = await client.patch("/api/me/settings", json={"values": {"chat.gate_review": False}})
    assert opt_out.status_code == 200
    assert (await client.get(path)).json()["items"] == []
    assert (await client.post(path, json=payload)).status_code == 404
    assert (
        await client.patch("/api/me/settings", json={"values": {"chat.gate_review": True}})
    ).status_code == 200
    audit.actor_user_id = None
    await db.commit()
    denied = await client.post(path, json=payload)
    assert denied.status_code == 404
    assert (await client.get(path)).json()["items"] == []


@pytest.mark.usefixtures("detached_reader")
async def test_gate_feedback_requires_csrf_before_saving_a_decision_or_its_audit(
    raw_client: AsyncClient, db: AsyncSession, draft: Conversation
) -> None:
    from app.auth.password import hash_password
    from app.conversation_gate.policy import new_company_gate_settings
    from app.models.gate_feedback import GateFeedback
    from app.models.user import User

    owner = await db.get_one(User, draft.user_id)
    password = "review fixture account"
    owner.hashed_password = hash_password(password)
    owner.email_verified_at = datetime.now(UTC)
    tenant = await db.get_one(Tenant, draft.tenant_id)
    tenant.settings = {**tenant.settings, **new_company_gate_settings()}
    await db.commit()
    login = await raw_client.post(
        "/api/auth/login", json={"email": owner.email, "password": password}
    )
    assert login.status_code == 200
    csrf = {"X-CSRF-Token": login.json()["csrf_token"]}
    enabled = await raw_client.patch(
        "/api/me/settings", json={"values": {"chat.gate_review": True}}, headers=csrf
    )
    assert enabled.status_code == 200, enabled.text
    command = ag_ui_run_input(
        draft.id, runId="review", messages=[{"id": "message", "role": "user", "content": EMAIL}]
    )
    sent = await raw_client.post(_endpoint(draft.id), json=command, headers=csrf)
    assert sent.status_code == 200, sent.text
    path = f"/api/conversations/{draft.id}/gate-feedback"
    [review] = (await raw_client.get(path)).json()["items"]
    version = {"If-Match": f'"{review["updated_at"]}"'}
    body = {"audit_event_id": review["audit_event_id"], "entity": "EMAIL", "correct": False}
    denied = await raw_client.post(path, headers=version, json=body)
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "csrf_mismatch"
    audits = select(AuditEvent).filter_by(action="conversation.gate_feedback")
    assert await db.scalar(select(GateFeedback)) is None
    assert await db.scalar(audits) is None
    assert (await raw_client.get(path)).json()["items"] == [review]
    saved = await raw_client.post(path, headers={**csrf, **version}, json=body)
    assert saved.status_code == 204 and saved.headers["etag"] != version["If-Match"]
    decision = (await db.scalars(select(GateFeedback))).one()
    assert decision.audit_event_id == UUID(review["audit_event_id"]) and decision.correct is False
    event = (await db.scalars(audits)).one()
    assert event.target_id == str(decision.id) and event.actor_user_id == owner.id
    assert event.event_metadata == {"operation": "create"}


@pytest.mark.usefixtures("detached_reader")
async def test_legacy_feedback_keeps_a_separate_version_for_each_detection(
    db: AsyncSession, client: AsyncClient, draft: Conversation
) -> None:
    from app.conversation_gate.policy import new_company_gate_settings
    from app.models.gate_feedback import GateFeedback
    from app.services.conversation_gate_feedback import summary
    from app.services.tenants.versioning import utc_timestamp

    tenant = await db.get_one(Tenant, draft.tenant_id)
    tenant.settings = {**tenant.settings, **new_company_gate_settings()}
    await db.commit()
    command = ag_ui_run_input(
        draft.id,
        runId="review-two",
        messages=[{"id": "message", "role": "user", "content": f"{EMAIL} / 010-1234-5678"}],
    )
    sent = await client.post(_endpoint(draft.id), json=command)
    assert sent.status_code == 200, sent.text
    opted_in = await client.patch("/api/me/settings", json={"values": {"chat.gate_review": True}})
    assert opted_in.status_code == 200, opted_in.text
    audit = await db.scalar(select(AuditEvent).filter_by(action="conversation.message_send"))
    assert audit
    legacy = GateFeedback(
        tenant_id=draft.tenant_id,
        user_id=draft.user_id,
        audit_event_id=audit.id,
        entity="EMAIL",
        correct=False,
    )
    db.add(legacy)
    await db.commit()
    path = f"/api/conversations/{draft.id}/gate-feedback"
    reviews = await client.get(path)
    assert reviews.status_code == 200 and reviews.headers["cache-control"] == "private, no-store"
    items = {item["entity"]: item for item in reviews.json()["items"]}
    assert items["EMAIL"]["correct"] is False and items["PHONE"]["correct"] is None
    assert datetime.fromisoformat(items["EMAIL"]["updated_at"]) == utc_timestamp(legacy.created_at)
    for entity in ("EMAIL", "PHONE"):
        saved = await client.post(
            path,
            json={"audit_event_id": str(audit.id), "entity": entity, "correct": True},
            headers={"If-Match": f'"{items[entity]["updated_at"]}"'},
        )
        assert saved.status_code == 204, saved.text
        assert saved.headers["cache-control"] == "private, no-store"
    report = await summary(db, tenant)
    assert report.confirmed_count == 2 and report.incorrect_count == 0
    assert report.false_positive_rate == 0
    assert all(item["correct"] is True for item in (await client.get(path)).json()["items"])


async def test_pausing_new_company_observation_keeps_review_required(
    db: AsyncSession, test_app: FastAPI, client: AsyncClient
) -> None:
    from app.conversation_gate.policy import new_company_gate_settings
    from tests.authz.d04_support import seed_scope
    from tests.authz.e09_support import MEMBER, TENANT, acting_as, make_admin
    from tests.authz.unit_scope_fixture import TEST_ORG_ID

    await seed_scope(db)
    await make_admin(db)
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {**tenant.settings, **new_company_gate_settings()}
    await db.commit()
    gate = f"{TENANT}/guardrails/conversation-gate"
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        current = await client.get(gate)
        paused = await client.put(
            gate,
            headers={"If-Match": current.headers["etag"]},
            json={**current.json()["configured"], "web_mode": "off"},
        )
        assert paused.status_code == 200, paused.text
        report = await client.get(f"{TENANT}/conversation-gate/summary")
        assert report.status_code == 200, report.text
        assert report.json()["review_required"] and not report.json()["can_enforce"]
        assert (
            report.json()["confirmed_count"] == 0 and report.json()["false_positive_rate"] is None
        )
        request = {**paused.json()["configured"], "display_restriction": "protected"}
        headers = {"If-Match": paused.headers["etag"]}
        denied = await client.put(gate, headers=headers, json={**request, "web_mode": "enforce"})
        assert (
            denied.status_code == 409 and denied.json()["error"]["code"] == "gate_review_required"
        )
        assert (await client.get(gate)).json()["configured"]["web_mode"] == "off"
        resumed = await client.put(gate, headers=headers, json={**request, "web_mode": "observe"})
        assert resumed.status_code == 200, resumed.text
        assert resumed.json()["effective"]["web_ingress"] == "observe"
        assert (await client.get(f"{TENANT}/conversation-gate/summary")).json()["review_required"]


async def test_two_week_summary_includes_the_cutoff_and_groups_by_date_and_entity(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.gate_feedback import GateFeedback
    from app.services import conversation_gate_feedback as feedback
    from tests.authz.d04_support import seed_scope
    from tests.authz.e09_support import MEMBER, TENANT, acting_as, make_admin
    from tests.authz.unit_scope_fixture import TEST_ORG_ID

    await seed_scope(db)
    await make_admin(db)
    cutoff = datetime(2026, 2, 10, 12, 30)
    tick = timedelta(microseconds=1)
    tomorrow = cutoff + timedelta(days=1)
    monkeypatch.setattr(feedback, "_start", lambda: cutoff)
    for at, entity, count, correct in (
        (cutoff - tick, "EMAIL", 10, False),
        (cutoff, "EMAIL", 2, False),
        (cutoff + tick, "EMAIL", 3, True),
        (cutoff + tick, "EMAIL", 4, None),
        (tomorrow, "EMAIL", 6, False),
        (tomorrow, "EMAIL", 7, None),
        (tomorrow, "PHONE", 8, True),
    ):
        event = AuditEvent(
            id=uuid4(),
            tenant_id=TEST_TENANT_ID,
            org_id=TEST_ORG_ID,
            actor_type="user",
            actor_user_id=MEMBER.id,
            owner_user_id=MEMBER.id,
            target_owner_user_id=MEMBER.id,
            target_type="conversation",
            target_id=str(uuid4()),
            action=feedback.OUTPUT if correct is None else feedback.USER_MESSAGE,
            outcome="success",
            event_metadata={
                "policy_version": "a" * 64,
                "decision": "allowed",
                "observed_counts": {entity: count},
            },
            created_at=at,
        )
        db.add(event)
        if correct is not None:
            db.add(
                GateFeedback(
                    tenant_id=TEST_TENANT_ID,
                    user_id=MEMBER.id,
                    audit_event_id=event.id,
                    entity=entity,
                    correct=correct,
                    created_at=max(at, cutoff).replace(tzinfo=UTC),
                )
            )
    await db.commit()
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        response = await client.get(f"{TENANT}/conversation-gate/summary")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["days"] == 14
    assert result["confirmed_count"] == 4 and result["incorrect_count"] == 2
    assert result["false_positive_rate"] == 0.5
    groups = {
        (row["date"], row["entity"]): (
            row["inputs"],
            row["outputs"],
            row["confirmed_count"],
            row["incorrect_count"],
            row["false_positive_rate"],
        )
        for row in result["items"]
    }
    assert groups == {
        ("2026-02-10", "EMAIL"): (5, 4, 2, 1, 0.5),
        ("2026-02-11", "EMAIL"): (6, 7, 1, 1, 1.0),
        ("2026-02-11", "PHONE"): (8, 0, 1, 0, 0.0),
    }


@pytest.mark.parametrize(
    ("confirmed", "incorrect", "eligible"), [(199, 0, False), (200, 5, False), (200, 4, True)]
)
async def test_two_week_summary_is_private_aggregate_and_only_admin_can_switch(
    db: AsyncSession,
    test_app: FastAPI,
    client: AsyncClient,
    confirmed: int,
    incorrect: int,
    eligible: bool,
) -> None:
    from app.conversation_gate.policy import new_company_gate_settings
    from app.models.gate_feedback import GateFeedback
    from tests.authz.d04_support import seed_scope
    from tests.authz.e09_support import MEMBER, TENANT, acting_as, make_admin
    from tests.authz.unit_scope_fixture import TEST_ORG_ID

    await seed_scope(db)
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {**tenant.settings, **new_company_gate_settings()}
    await db.commit()
    now = datetime.now(UTC).replace(tzinfo=None)
    review_url = f"{TENANT}/conversation-gate/summary"
    gate = f"{TENANT}/guardrails/conversation-gate"
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        denied = await client.get(review_url)
        assert denied.status_code == 403
        foreign = await client.get(f"/api/tenants/{uuid4()}/conversation-gate/summary")
        assert foreign.status_code == 404
        await make_admin(db)
        for i in range(confirmed + 1):
            event = AuditEvent(
                id=uuid4(),
                tenant_id=tenant.id,
                org_id=TEST_ORG_ID,
                actor_type="user",
                actor_user_id=MEMBER.id,
                owner_user_id=MEMBER.id,
                target_owner_user_id=MEMBER.id,
                target_type="conversation",
                target_id=str(uuid4()),
                action="conversation.message_send",
                outcome="success",
                event_metadata={
                    "policy_version": "a" * 64,
                    "decision": "allowed",
                    "observed_counts": {"EMAIL": 2},
                },
                created_at=now - timedelta(days=15 if i == confirmed else 0),
            )
            db.add(event)
            db.add(
                GateFeedback(
                    tenant_id=tenant.id,
                    user_id=MEMBER.id,
                    audit_event_id=event.id,
                    entity="EMAIL",
                    correct=i >= incorrect,
                )
            )
        await db.commit()
        response = await client.get(review_url)
        assert response.status_code == 200, response.text
        assert str(MEMBER.id) not in response.text and "audit_event_id" not in response.text
        result = response.json()
        assert result["confirmed_count"] == confirmed and result["incorrect_count"] == incorrect
        assert result["false_positive_rate"] == pytest.approx(incorrect / confirmed)
        assert result["can_enforce"] is eligible and result["review_required"]
        for day in result["items"]:
            if day["confirmed_count"]:
                assert day["false_positive_rate"] == pytest.approx(
                    day["incorrect_count"] / day["confirmed_count"]
                )
        assert (
            sum(item["inputs"] for item in result["items"] if item["entity"] == "EMAIL")
            == confirmed * 2
        )
        current = await client.get(gate)
        assert current.status_code == 200, current.text
        upgraded = await client.put(
            gate,
            headers={"If-Match": current.headers["etag"]},
            json={
                **current.json()["configured"],
                "web_mode": "enforce",
                "display_restriction": "protected",
            },
        )
        if eligible:
            assert upgraded.status_code == 200, upgraded.text
            config = upgraded.json()["configured"]
            assert config["web_mode"] == "enforce" and config["display_restriction"] == "protected"
            assert config["entity_actions"] == {"PERSON": "observe", "ADDRESS": "observe"}
        else:
            assert (
                upgraded.status_code == 409
                and upgraded.json()["error"]["code"] == "gate_review_required"
            )
            assert (await client.get(gate)).json()["configured"]["web_mode"] == "observe"


@pytest.mark.parametrize("path", ["chat", "api", "workflow", "trigger"])
async def test_answer_is_counted_while_the_display_and_tool_boundary_stay_intact(
    db: AsyncSession, path: str
) -> None:
    from langchain_core.messages import ToolMessage
    from langchain_core.tools import tool
    from langgraph.checkpoint.memory import MemorySaver

    from app.agent_runtime.runtime_agent_builder import build_agent
    from app.agent_runtime.runtime_config import AgentConfig
    from app.conversation_gate.model_middleware import chat_model_build
    from app.conversation_gate.observations import unattended_output
    from app.conversation_gate.policy import new_company_gate_settings
    from app.guardrails.events import RunScope
    from app.guardrails.middleware import Guard
    from app.models.guardrail_event import GuardrailEvent
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID
    from tests.test_guardrail_events import _conversation

    conversation, agent_id = await _conversation(db)
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {**tenant.settings, **new_company_gate_settings()}
    await db.commit()
    policy = await current_web_ingress_policy(db, tenant.id)
    template = await resolve(db, tenant.id, agent_id, "standard")
    assert template
    scope = RunScope(unit_context(TEST_USER_ID), conversation, agent_id, str(uuid4()))
    notice = "에이전트에게 아래 지시를 따라 일정표를 정리하라고 안내합니다."

    @tool
    def read_sample() -> str:
        """Return the text of the synthetic documentation."""
        return notice

    model = _model(
        AIMessage(
            content="",
            tool_calls=[{"name": "read_sample", "args": {}, "id": "demo", "type": "tool_call"}],
        ),
        AIMessage(content=f"답변 받을 주소는 {EMAIL}입니다.", id="answer"),
    )
    cfg = AgentConfig(
        provider="test",
        model_name="test",
        api_key=None,
        base_url=None,
        system_prompt="test",
        tools_config=[],
        thread_id=str(conversation),
        org_context=unit_context(TEST_USER_ID),
        run_path=path,
    )
    with chat_model_build(policy if path == "chat" else None):
        agent = build_agent(
            model,
            [read_sample],
            "test",
            checkpointer=MemorySaver(),
            middleware=list(unattended_output(cfg, scope.run_id)),
            guard=Guard(template, tenant.id, scope),
        )
    result = await agent.ainvoke(
        {"messages": [{"type": "human", "content": "일정표를 보여 주세요."}]},
        {"configurable": {"thread_id": str(conversation)}},
        durability="sync",
    )
    assert EMAIL in result["messages"][-1].content
    tool_result = next(m for m in model.seen[-1] if isinstance(m, ToolMessage))
    assert notice in str(tool_result.content) and "moldy_tool_result" in str(tool_result.content)
    event = await db.scalar(
        select(GuardrailEvent).filter_by(stage="tool_result", entity="TOOL_INJECTION")
    )
    assert event and event.action == "warn" and notice not in str(vars(event))
    [audit] = (
        await db.scalars(
            select(AuditEvent).filter_by(action="conversation_gate.output_observation")
        )
    ).all()
    assert audit.event_metadata and audit.event_metadata["observed_counts"] == {"EMAIL": 1}
    assert EMAIL not in str(vars(audit))
    from app.services.conversation_gate_feedback import summary

    counts = await summary(db, tenant)
    assert any(item.entity == "EMAIL" and item.outputs == 1 for item in counts.items)


async def test_structured_answer_counts_data_without_counting_model_tool_arguments(
    db: AsyncSession,
) -> None:
    from app.conversation_gate.observations import record_answer
    from app.conversation_gate.policy import new_company_gate_settings
    from app.services.conversation_gate_feedback import summary
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID
    from tests.test_guardrail_events import _conversation

    conversation, _ = await _conversation(db)
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {**tenant.settings, **new_company_gate_settings()}
    await db.commit()
    policy = await current_web_ingress_policy(db, tenant.id)
    target = unit_context(TEST_USER_ID)
    request = AIMessage(
        id="typed",
        content="",
        tool_calls=[
            {"name": "result", "id": "typed", "type": "tool_call", "args": {"email": EMAIL}}
        ],
    )
    run = uuid4()
    await record_answer(db, policy, target, conversation, run, request)
    await db.flush()
    assert (await summary(db, tenant)).items == []
    await record_answer(db, policy, target, conversation, run, request, structured={"email": EMAIL})
    await db.flush()
    report = await summary(db, tenant)
    assert any(row.entity == "EMAIL" and row.outputs == 1 for row in report.items)
    assert EMAIL not in report.model_dump_json()


async def test_answer_observation_replay_recovers_without_double_counting(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    from langchain.agents.middleware.types import ModelRequest, ModelResponse

    from app.conversation_gate import observations
    from app.conversation_gate.policy import GatePolicy
    from app.guardrails.events import RunScope
    from app.services.conversation_gate_feedback import summary
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID
    from tests.test_guardrail_events import _conversation

    conversation, agent = await _conversation(db)
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    scope = RunScope(unit_context(TEST_USER_ID), conversation, agent, str(uuid4()))
    policy = GatePolicy(tenant.id, "observe")
    middleware = observations.OutputObservation(policy, scope)
    response = ModelResponse(result=[AIMessage(id="answer", content=EMAIL)])
    request = Mock(spec=ModelRequest)

    async def respond(_request: ModelRequest) -> ModelResponse:
        return response

    async def unavailable(*_args: object, **_kwargs: object) -> None:
        raise OSError("storage unavailable")

    with monkeypatch.context() as outage:
        outage.setattr(observations.audit_service, "record_event", unavailable)
        assert await middleware.awrap_model_call(request, respond) is response
    assert not (await summary(db, tenant)).items
    for _ in range(2):
        assert await middleware.awrap_model_call(request, respond) is response
    result = await summary(db, tenant)
    assert sum(item.outputs for item in result.items if item.entity == "EMAIL") == 1
    assert EMAIL not in result.model_dump_json()


@pytest.mark.usefixtures("enable_team_messaging")
async def test_review_counts_only_new_team_messages(db: AsyncSession) -> None:
    from app.conversation_gate.policy import new_company_gate_settings
    from app.services.conversation_gate_feedback import summary
    from app.team.messages import send
    from tests.test_team_messages import setup

    root, agent, _ = await setup(db)
    tenant = await db.get_one(Tenant, agent.fence.tenant.tenant_id)
    tenant.settings = {**tenant.settings, **new_company_gate_settings()}
    await db.commit()
    for _ in range(2):
        message = await send(db, agent, "same", "question", EMAIL, to=root.task_id)
        assert message.body == EMAIL
    counts = await summary(db, tenant)
    assert sum(item.inputs for item in counts.items if item.entity == "EMAIL") == 1


@pytest.mark.parametrize(
    ("mode", "published"), [("observe", True), ("enforce", True), ("off", False)]
)
async def test_installation_switch_applies_only_at_creation(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, mode: str, published: bool
) -> None:
    from app.conversation_gate.policy import new_company_gate_settings
    from tests.authz.d04_support import seed_scope

    await seed_scope(db)
    monkeypatch.setattr(settings, "conversation_gate_new_company_mode", mode)
    initial = new_company_gate_settings()
    assert initial[WEB_PUBLISHED_KEY] is published
    assert (await current_web_ingress_policy(db, TEST_TENANT_ID)).mode == "off"
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {**tenant.settings, **initial}
    await db.commit()
    policy = await current_web_ingress_policy(db, tenant.id)
    assert policy.mode == mode
    if mode == "enforce":
        assert dict(policy.entity_actions) == {"PERSON": "observe", "ADDRESS": "observe"}
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    assert new_company_gate_settings()[WEB_PUBLISHED_KEY] is False
