"""The auxiliary model may see a private image only under the current org and run."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.company_catalog import CREDENTIAL_ORGS_KEY, with_designation
from app.models.conversation_run import ConversationRun
from app.models.organization import OrganizationMember, OrganizationRoleGrant, Tenant
from app.services.chat import image_description_provider as provider

if TYPE_CHECKING:
    from tests.authz.image_description_fixture import Case
    from tests.authz.org_context_fixture import OrgFixture
    from tests.authz.private_scope_fixture import PrivateScopes

pytest_plugins = ["tests.authz.image_description_fixture"]


async def test_org_admin_opts_in_and_disables_without_widening_member_rights(
    case: Case,
    db: AsyncSession,
    raw_client: AsyncClient,
    org_fixture: OrgFixture,
) -> None:
    case.org.settings = {}
    await db.commit()
    path = f"/api/orgs/{case.org.id}"
    initial = await raw_client.get(path)
    assert initial.status_code == 200
    headers = {**org_fixture.session.headers(), "If-Match": initial.headers["etag"]}
    body = {"settings": {"image_description": case.policy_settings()}}
    denied = await raw_client.patch(path, headers=headers, json=body)
    assert denied.status_code == 403

    db.add(
        OrganizationRoleGrant(
            tenant_id=case.context.tenant_id,
            org_id=case.org.id,
            role="admin",
            principal_type="user",
            principal_id=case.context.user_id,
        )
    )
    await db.commit()
    enabled = await raw_client.patch(path, headers=headers, json=body)
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["settings"]["image_description"]["model_id"] == str(case.model.id)
    disabled = await raw_client.patch(
        path,
        headers={**headers, "If-Match": enabled.headers["etag"]},
        json={"settings": {"image_description": None}},
    )
    assert disabled.status_code == 200
    with pytest.raises(provider.ImageDescriptionDenied) as denied_call:
        await case.resolve(db, dispatch=True)
    assert denied_call.value.code == "policy_disabled"


async def test_pin_and_history_never_open_key_and_cancel_blocks_dispatch(
    case: Case,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    open_key = AsyncMock(side_effect=AssertionError("pin/history attempted to decrypt"))
    monkeypatch.setattr(provider, "open_values", open_key)
    pinned = await case.resolve(db)
    assert pinned.model_id == case.model.id
    assert pinned.attachment.id == case.attachment.id
    case.run.status, case.run.is_active = "completed", False
    await db.commit()
    assert (await case.resolve(db)).policy_fingerprint == pinned.policy_fingerprint
    with pytest.raises(provider.ImageDescriptionDenied):
        await case.resolve(db, dispatch=True)
    open_key.assert_not_awaited()


async def test_authorized_model_records_measured_usage_and_actual_cost(
    case: Case,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import database
    from tests.conftest import TestSession

    monkeypatch.setattr(database, "async_session", TestSession)
    key = "private-fixture-key"
    open_key = AsyncMock(return_value={"api_key": key})
    send = AsyncMock(return_value=("Blue bar", 20, 3))
    monkeypatch.setattr(provider, "open_values", open_key)
    monkeypatch.setattr(provider, "send_image_description", send)
    target = await case.resolve(db, dispatch=True)
    result = await provider.describe_image(
        target, image=b"imagebits", mime_type="image/png", question="What is drawn?"
    )
    assert result.description == "Blue bar"
    assert (result.input_tokens, result.output_tokens) == (20, 3)
    assert result.estimated_cost_usd == Decimal("0.00026")
    assert result.credential_scope == "personal"
    assert key not in repr(target)
    send.assert_awaited_once()
    call = send.await_args
    assert call is not None
    assert call.kwargs["endpoint"] == "https://api.openai.com/v1/chat/completions"
    assert call.kwargs["image"] == b"imagebits"
    assert call.kwargs["question"] == "What is drawn?"


async def test_same_user_in_other_company_cannot_read_or_send(
    case: Case,
    db: AsyncSession,
    private_scopes: PrivateScopes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    open_key = AsyncMock()
    monkeypatch.setattr(provider, "open_values", open_key)
    for dispatch in (False, True):
        with pytest.raises(provider.ImageDescriptionDenied):
            await case.resolve(db, context=private_scopes.second, dispatch=dispatch)
    open_key.assert_not_awaited()


async def test_current_member_removed_after_pin_loses_access(
    case: Case,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await case.resolve(db)
    member = await db.get(OrganizationMember, (case.org.id, case.context.user_id))
    assert member is not None
    member.status = "removed"
    await db.commit()
    open_key = AsyncMock()
    monkeypatch.setattr(provider, "open_values", open_key)
    with pytest.raises(provider.ImageDescriptionDenied):
        await case.resolve(db, dispatch=True)
    open_key.assert_not_awaited()


async def test_attachment_unlinked_between_pin_and_dispatch_is_refused(
    case: Case,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await case.resolve(db)
    case.attachment.conversation_id = None
    await db.commit()
    open_key = AsyncMock()
    monkeypatch.setattr(provider, "open_values", open_key)
    with pytest.raises(provider.ImageDescriptionDenied):
        await case.resolve(db, dispatch=True)
    open_key.assert_not_awaited()


async def test_visible_model_disabled_by_catalog_after_pin_is_refused(
    case: Case,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await case.resolve(db)
    case.org.settings = {
        **case.org.settings,
        "catalog_policy": {
            "items": [{"type": "model", "id": str(case.model.id), "enabled": False}]
        },
    }
    await db.commit()
    open_key = AsyncMock()
    monkeypatch.setattr(provider, "open_values", open_key)
    with pytest.raises(provider.ImageDescriptionDenied):
        await case.resolve(db, dispatch=True)
    open_key.assert_not_awaited()


async def test_over_budget_and_unknown_prices_stop_before_any_send(
    case: Case,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    send = AsyncMock()
    monkeypatch.setattr(provider, "send_image_description", send)
    monkeypatch.setattr(provider, "open_values", AsyncMock(return_value={"api_key": "fixture"}))
    case.org.settings = {"image_description": {**case.policy_settings(), "max_cost_usd": "0.001"}}
    await db.commit()
    with pytest.raises(provider.ImageDescriptionDenied) as denied:
        await case.resolve(db, dispatch=True)
    assert denied.value.code == "budget_limit"
    case.org.settings = {"image_description": case.policy_settings()}
    case.model.cost_per_input_token = None
    await db.commit()
    with pytest.raises(provider.ImageDescriptionDenied):
        await case.resolve(db, dispatch=True)
    send.assert_not_awaited()


async def test_selected_credential_in_another_membership_is_never_decrypted(
    case: Case,
    db: AsyncSession,
    private_scopes: PrivateScopes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = private_scopes.second
    case.credential.org_id, case.credential.tenant_id = other.org_id, other.tenant_id
    await db.commit()
    open_key = AsyncMock()
    monkeypatch.setattr(provider, "open_values", open_key)
    with pytest.raises(provider.ImageDescriptionDenied):
        await case.resolve(db, dispatch=True)
    open_key.assert_not_awaited()


async def test_company_key_requires_live_designation_to_run_org(
    case: Case,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    credential = case.credential
    credential.user_id, credential.org_id = None, None
    credential.is_system, credential.scope = True, "tenant"
    tenant = await db.get(Tenant, case.context.tenant_id)
    assert tenant is not None
    tenant.settings = with_designation(
        tenant.settings, CREDENTIAL_ORGS_KEY, credential.id, (case.org.id,)
    )
    await db.commit()
    open_key = AsyncMock(return_value={"api_key": "company-fixture"})
    monkeypatch.setattr(provider, "open_values", open_key)
    await case.resolve(db, dispatch=True)
    open_key.assert_awaited_once()
    tenant.settings = with_designation(tenant.settings, CREDENTIAL_ORGS_KEY, credential.id, ())
    await db.commit()
    with pytest.raises(provider.ImageDescriptionDenied):
        await case.resolve(db, dispatch=True)
    assert open_key.await_count == 1


async def test_model_permission_withdrawn_after_pin_is_not_memoized(
    case: Case, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.authz.f05_support import enforce

    actor = f"user:{case.context.user_id}"
    model_grant = (actor, "can_use", f"llm_model:{case.model.id}")
    key_grant = (actor, "can_use", f"credential:{case.credential.id}")
    monkeypatch.setattr(provider, "runtime_authz", lambda: enforce(model_grant, key_grant))
    await case.resolve(db)
    monkeypatch.setattr(provider, "runtime_authz", lambda: enforce(key_grant))
    open_key = AsyncMock()
    monkeypatch.setattr(provider, "open_values", open_key)
    with pytest.raises(provider.ImageDescriptionDenied):
        await case.resolve(db, dispatch=True)
    open_key.assert_not_awaited()


async def test_rotated_compatible_credential_base_cannot_redirect_private_image(
    case: Case, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = "https://vision.example/v1"
    case.model.provider, case.model.base_url = "openai_compatible", base
    case.credential.definition_key, case.credential.allowed_hosts = (
        "openai_compatible",
        ["vision.example"],
    )
    case.org.settings = {
        "image_description": {
            "model_id": str(case.model.id),
            "provider": "openai_compatible",
            "base_url": base,
        }
    }
    await db.commit()
    await case.resolve(db)
    monkeypatch.setattr(
        provider,
        "open_values",
        AsyncMock(return_value={"api_key": "fixture", "base_url": "https://changed.example/v1"}),
    )
    send = AsyncMock()
    monkeypatch.setattr(provider, "send_image_description", send)
    with pytest.raises(provider.ImageDescriptionDenied) as denied:
        await case.resolve(db, dispatch=True)
    assert denied.value.code == "access_denied"
    send.assert_not_awaited()


async def test_upload_caps_and_cancel_signal_win_before_key_open(
    case: Case, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime

    await case.resolve(db)
    open_key = AsyncMock()
    monkeypatch.setattr(provider, "open_values", open_key)
    case.attachment.size_bytes = 4 * 1024 * 1024 + 1
    await db.commit()
    with pytest.raises(provider.ImageDescriptionDenied) as oversized:
        await case.resolve(db, dispatch=True)
    assert oversized.value.code == "size_limit"
    case.attachment.size_bytes = 9
    case.run.cancel_requested_at = datetime.now(UTC).replace(tzinfo=None)
    await db.commit()
    with pytest.raises(provider.ImageDescriptionDenied) as cancelled:
        await case.resolve(db, dispatch=True)
    assert cancelled.value.code == "access_denied"
    open_key.assert_not_awaited()


async def test_queued_pin_matches_accepted_run_without_opening_key(
    case: Case, db: AsyncSession, private_scopes: PrivateScopes, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = case.run
    await db.delete(run)
    await db.commit()
    open_key = AsyncMock(side_effect=AssertionError("a pin cannot open the provider key"))
    monkeypatch.setattr(provider, "open_values", open_key)
    ids = {"conversation_id": run.conversation_id, "attachment_id": case.attachment.id}
    pin = await provider.resolve_queued_image_description_target(db, context=case.context, **ids)
    with pytest.raises(provider.ImageDescriptionDenied):
        await provider.resolve_queued_image_description_target(
            db, context=private_scopes.second, **ids
        )
    case.run = ConversationRun(
        conversation_id=run.conversation_id,
        agent_id=run.agent_id,
        user_id=run.user_id,
        tenant_id=run.tenant_id,
        org_id=run.org_id,
        source="chat",
        run_source="CHAT",
        status="running",
        is_active=True,
        credential_subject_user_id=run.credential_subject_user_id,
        resource_owner_user_id=run.resource_owner_user_id,
        invoker_type="user",
    )
    db.add(case.run)
    await db.commit()
    target = await case.resolve(db)
    assert target.policy_fingerprint == pin.policy_fingerprint
    assert target.model_id == pin.model_id == case.model.id
    open_key.assert_not_awaited()


async def test_policy_disabled_then_restored_invalidates_queued_pin(
    case: Case,
    db: AsyncSession,
    raw_client: AsyncClient,
    org_fixture: OrgFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    open_key = AsyncMock(side_effect=AssertionError("rechecking a queue pin cannot decrypt"))
    monkeypatch.setattr(provider, "open_values", open_key)
    db.add(
        OrganizationRoleGrant(
            tenant_id=case.context.tenant_id,
            org_id=case.org.id,
            role="admin",
            principal_type="user",
            principal_id=case.context.user_id,
        )
    )
    await db.commit()
    ids = {"conversation_id": case.run.conversation_id, "attachment_id": case.attachment.id}
    original = await provider.resolve_queued_image_description_target(
        db, context=case.context, **ids
    )
    url = f"/api/orgs/{case.org.id}"
    current = await raw_client.get(url)
    assert current.status_code == 200
    settings = current.json()["settings"]["image_description"]
    disabled = await raw_client.patch(
        url,
        headers={**org_fixture.session.headers(), "If-Match": current.headers["etag"]},
        json={"settings": {"image_description": None}},
    )
    assert disabled.status_code == 200
    with pytest.raises(provider.ImageDescriptionDenied) as unavailable:
        await provider.resolve_queued_image_description_target(db, context=case.context, **ids)
    assert unavailable.value.code == "policy_disabled"
    restored = await raw_client.patch(
        url,
        headers={**org_fixture.session.headers(), "If-Match": disabled.headers["etag"]},
        json={"settings": {"image_description": settings}},
    )
    assert restored.status_code == 200
    assert restored.json()["settings"]["image_description"] == settings
    fresh = await provider.resolve_queued_image_description_target(db, context=case.context, **ids)
    assert fresh.model_id == original.model_id
    assert fresh.policy_fingerprint != original.policy_fingerprint
    assert fresh.policy_fingerprint == (await case.resolve(db)).policy_fingerprint
    open_key.assert_not_awaited()


@pytest.mark.parametrize("status", [200, 503])
async def test_official_image_uses_its_authorized_attempt_and_no_direct_fallback(
    case: Case,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
) -> None:
    import httpx
    from sqlalchemy import select

    from app import database
    from app.config import settings
    from app.llm_authz.tokens import verify
    from app.llm_gateway import adapters
    from app.models.execution_contract import Attempt, Reservation
    from app.models.spend_event import SpendEvent
    from tests.conftest import TestSession
    from tests.test_image_description_wire import completion

    monkeypatch.setattr(database, "async_session", TestSession)
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setattr(settings, "llm_agentgateway_url", "http://gateway.test")
    monkeypatch.setattr(settings, "llm_authz_token_secret", "fixture" * 8)
    monkeypatch.setattr(
        provider, "open_values", AsyncMock(return_value={"api_key": "synthetic-key"})
    )
    sent: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(status, json=completion("파란 막대", 20, 3))

    monkeypatch.setattr(
        adapters,
        "outbound_http_client",
        lambda **_kw: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    target = await case.resolve(db, dispatch=True)
    call = provider.describe_image(
        target, image=b"fixture", mime_type="image/png", question="무슨 색인가요?"
    )
    if status == 200:
        result = await call
        assert result.description == "파란 막대"
        [entry] = (await db.scalars(select(SpendEvent))).all()
        assert (entry.purpose, entry.cost_usd) == ("image_description", Decimal("0.00026"))
    else:
        with pytest.raises(provider.ImageDescriptionDenied) as failed:
            await call
        assert failed.value.code == "provider_failed"
        assert await db.scalar(select(SpendEvent)) is None
    [request] = sent
    assert str(request.url) == "http://gateway.test/openai/v1/chat/completions"
    grant = verify(request.headers["authorization"].removeprefix("Bearer "))
    [attempt] = (await db.scalars(select(Attempt))).all()
    assert (attempt.attempt_id, attempt.transport) == (grant.attempt_id, "agentgateway")
    assert (grant.org_id, grant.credential_id) == (case.org.id, case.credential.id)
    if status == 503:
        assert (attempt.http_status, attempt.error_kind) == (503, "gateway")
    assert await db.scalar(select(Reservation).where(Reservation.state == "dispatching")) is None


async def test_both_image_transports_book_the_same_request_under_the_retired_caller_setting(
    case: Case, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    import httpx
    from sqlalchemy import select

    from app import database
    from app.config import settings
    from app.llm_authz.tokens import verify
    from app.llm_gateway import adapters
    from app.models.execution_contract import Attempt, Reservation
    from app.models.spend_event import SpendEvent
    from tests.conftest import TestSession
    from tests.test_image_description_wire import completion, respond_with

    monkeypatch.setattr(database, "async_session", TestSession)
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setattr(settings, "llm_agentgateway_url", "http://gateway.test")
    monkeypatch.setattr(settings, "llm_authz_token_secret", "fixture" * 8)
    monkeypatch.setattr(
        provider, "open_values", AsyncMock(return_value={"api_key": "synthetic-image-key"})
    )
    sent: list[httpx.Request] = []

    def reply(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json=completion("파란 막대", 20, 3))

    respond_with(monkeypatch, reply)
    monkeypatch.setattr(
        adapters,
        "outbound_http_client",
        lambda **_kw: httpx.AsyncClient(transport=httpx.MockTransport(reply)),
    )

    async def describe():
        target = await case.resolve(db, dispatch=True)
        return await provider.describe_image(
            target, image=b"fixture", mime_type="image/png", question="무슨 색인가요?"
        )

    with monkeypatch.context() as disabled:
        disabled.setenv("LLM_GATEWAY_CALLERS", "moderation")
        disabled.setattr(settings, "llm_gateway_transport", "direct")
        original = await describe()
        assert original.description == "파란 막대"
        assert (original.input_tokens, original.output_tokens) == (20, 3)
        assert await db.scalar(select(Attempt.transport)) == "direct"
        assert await db.scalar(select(SpendEvent.cost_usd)) == Decimal("0.00026")
    restored = await describe()
    direct, gateway = sent
    assert str(direct.url) == "https://api.openai.com/v1/chat/completions"
    assert direct.headers["authorization"] == "Bearer synthetic-image-key"
    assert str(gateway.url) == "http://gateway.test/openai/v1/chat/completions"
    assert json.loads(direct.content) == json.loads(gateway.content)
    assert restored.description == original.description
    assert (restored.input_tokens, restored.output_tokens) == (20, 3)
    assert restored.credential_scope == original.credential_scope
    assert original.estimated_cost_usd == restored.estimated_cost_usd == Decimal("0.00026")
    grant = verify(gateway.headers["authorization"].removeprefix("Bearer "))
    attempts = {a.transport: a for a in await db.scalars(select(Attempt))}
    assert attempts["direct"].attempt_id != grant.attempt_id
    assert (attempts["agentgateway"].attempt_id, grant.credential_id) == (
        grant.attempt_id,
        case.credential.id,
    )
    entries = (await db.scalars(select(SpendEvent))).all()
    holds = (await db.scalars(select(Reservation))).all()
    assert [(entry.purpose, entry.cost_usd) for entry in entries] == [
        ("image_description", Decimal("0.00026"))
    ] * 2
    assert {r.effect_id for r in holds} == {a.effect_id for a in attempts.values()}
    assert [(r.state, r.actual_amount) for r in holds] == [("settled", Decimal("0.00026"))] * 2
