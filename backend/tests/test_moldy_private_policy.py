"""Use the web policy in both directions with only the model response substituted."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from pydantic import SecretStr
from sqlalchemy import select

from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel
from app.authz.runtime import legacy_service
from app.config import settings
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.ingress import inspect_text
from app.exceptions import ConflictError
from app.models.conversation_run_input import ConversationRunInput
from app.models.guardrail_template import GuardrailTemplate, GuardrailTemplateVersion
from app.models.moldy import MoldyPrivateSession, PrivateTextSlot
from app.models.organization import Tenant
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.schemas.moldy_private import PrivateTurn
from app.services import moldy_private as private
from app.services import moldy_private_turn as runner
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.test_conversation_gate_web_input_shapes import _publish_policy
from tests.test_moldy_private import login as login
from tests.test_moldy_sessions import configured as configured


async def _require_email_guard(db, action: str) -> GuardrailTemplate:
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    template_id = uuid4()
    rule = {
        "id": "locked",
        "stages": ["llm_send" if action == "redact" else "input", "output"],
        "packs": ["common"],
        "entities": ["EMAIL"],
        "action": action,
    }
    tenant.settings = {
        **tenant.settings,
        "guardrails": {"mode": "enforced", "default_template": f"company:{template_id}"},
    }
    template = GuardrailTemplate(
        id=template_id,
        tenant_id=tenant.id,
        name="Private chat policy",
        status="published",
        published_version=1,
        draft_rules=[rule],
    )
    db.add_all(
        [
            template,
            GuardrailTemplateVersion(
                tenant_id=tenant.id, template_id=template_id, version=1, rules=[rule]
            ),
        ]
    )
    await db.commit()
    return template


@pytest.mark.parametrize("company_only", [False, True])
@pytest.mark.parametrize("case", ["redact", "block_input", "block_output"])
async def test_temporary_text_obeys_web_and_company_rules(
    db, configured, login, monkeypatch, case, caplog, company_only
) -> None:
    action = "redact" if case == "redact" else "block"
    if company_only:
        await _require_email_guard(db, action)
    await _publish_policy(
        db,
        ConversationGateConfig(
            web_mode="off" if company_only else "enforce",
            on_detection=action,
            prohibit_original=not company_only,
            required_detector="common",
        ),
    )
    ctx, authz = unit_context(TEST_USER_ID), legacy_service()
    monkeypatch.setitem(runner.PROVIDER_MAP, "e2e_scripted", E2EScriptedChatModel)
    sender, recipient = "input@books.example.invalid", "reply@books.example.invalid"
    invoke = AsyncMock(return_value=AIMessage(content="연락처 " + recipient))
    monkeypatch.setattr(runner, "invoke", invoke)
    opened = await private.start(db, ctx, login, configured, authz)
    message = "담당자 연락처를 알려 주세요." if case == "block_output" else "문의 " + sender
    data = PrivateTurn(request_id=uuid4(), revision=0, text=SecretStr(message))
    lease = SecretStr(opened.lease)
    session = await db.get_one(MoldyPrivateSession, opened.session_id)

    async def send():
        return await runner.send(db, ctx, authz, login, session.id, lease, data)

    if case == "redact":
        result = await send()
        assert result.messages[0].text == "문의 [이메일]"
        assert result.messages[1].text == "연락처 [이메일]"
        assert await send() == result
        assert private.text_for(session).messages == result.messages
    else:
        with pytest.raises(GateRejected):
            await send()
        assert not private.text_for(session).messages
    assert invoke.await_count == (0 if case == "block_input" else 1)
    if invoke.await_count:
        assert invoke.await_args is not None
        message_sent = invoke.await_args.args[-1][-1].content
        assert message_sent == ("문의 [이메일]" if case == "redact" else message)
    assert not await db.scalar(select(PrivateTextSlot.id))
    assert not await db.scalar(select(ConversationRunInput.id))
    assert sender not in caplog.text and recipient not in caplog.text


async def test_company_only_does_not_activate_unpublished_web_rules(db, configured) -> None:
    await _require_email_guard(db, "redact")
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {
        **tenant.settings,
        SETTINGS_KEY: ConversationGateConfig(
            web_mode="enforce", on_detection="block", prohibit_original=True
        ).model_dump(mode="json"),
        WEB_PUBLISHED_KEY: False,
    }
    await db.commit()
    ctx = unit_context(TEST_USER_ID)
    policy = await private.policy_for(db, ctx)
    text = "결과는 test@books.example.invalid 또는 010-1234-5678로 보내세요."
    assert await inspect_text(policy, text) == "결과는 [이메일] 또는 010-1234-5678로 보내세요."


@pytest.mark.parametrize("published", [True, False])
async def test_company_revision_invalidates_restore_and_replay(
    db, configured, login, monkeypatch, published
) -> None:
    await _publish_policy(
        db,
        ConversationGateConfig(
            web_mode="enforce" if published else "off", prohibit_original=published
        ),
    )
    template = await _require_email_guard(db, "redact")
    ctx, authz = unit_context(TEST_USER_ID), legacy_service()
    monkeypatch.setitem(runner.PROVIDER_MAP, "e2e_scripted", E2EScriptedChatModel)
    invoke = AsyncMock(return_value=AIMessage(content="책장에 있는 자료를 찾았어요."))
    monkeypatch.setattr(runner, "invoke", invoke)
    opened = await private.start(db, ctx, login, configured, authz)
    data = PrivateTurn(request_id=uuid4(), revision=0, text=SecretStr("자료를 찾아주세요."))
    lease = SecretStr(opened.lease)
    args = (db, ctx, authz, login, opened.session_id, lease, data)
    assert len((await runner.send(*args)).messages) == 2
    template.published_version = 2
    db.add(
        GuardrailTemplateVersion(
            tenant_id=TEST_TENANT_ID,
            template_id=template.id,
            version=2,
            rules=[{**template.draft_rules[0], "action": "block"}],
        )
    )
    await db.commit()
    with pytest.raises(ConflictError):
        await private.tab(db, ctx, login, opened.session_id, lease)
    with pytest.raises(ConflictError):
        await runner.send(*args)
    invoke.assert_awaited_once()


async def test_emergency_pause_respects_automatic_protection_and_explicit_off(
    db, configured, login, monkeypatch
) -> None:
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {
        k: v for k, v in tenant.settings.items() if k not in (SETTINGS_KEY, WEB_PUBLISHED_KEY)
    }
    await db.commit()
    ctx = unit_context(TEST_USER_ID)
    monkeypatch.setattr(settings, "conversation_gate_web_default_enabled", True)
    opened = await private.start(db, ctx, login, configured, legacy_service())
    args = (db, ctx, login, opened.session_id, SecretStr(opened.lease))
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    with pytest.raises(ConflictError):
        await private.tab(*args)
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    assert (await private.tab(*args)).id == opened.session_id
    await _publish_policy(db, ConversationGateConfig(web_mode="off"))
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    assert (await private.policy_for(db, ctx)).mode == "off"


async def test_emergency_pause_during_admission_prevents_model_send(
    db, configured, login, monkeypatch
) -> None:
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))
    ctx, authz = unit_context(TEST_USER_ID), legacy_service()
    monkeypatch.setitem(runner.PROVIDER_MAP, "e2e_scripted", E2EScriptedChatModel)
    opened = await private.start(db, ctx, login, configured, authz)
    reserve = runner.admit_run

    async def pause(*args, **kwargs):
        await reserve(*args, **kwargs)
        monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)

    invoke = AsyncMock(return_value=AIMessage(content="대화 답변"))
    monkeypatch.setattr(runner, "admit_run", pause)
    monkeypatch.setattr(runner, "invoke", invoke)
    data = PrivateTurn(request_id=uuid4(), revision=0, text=SecretStr("자료를 찾아주세요."))
    with pytest.raises(ConflictError):
        await runner.send(db, ctx, authz, login, opened.session_id, SecretStr(opened.lease), data)
    invoke.assert_not_awaited()
    assert not await db.scalar(select(PrivateTextSlot.id))
    session = await db.get_one(MoldyPrivateSession, opened.session_id)
    assert session.pending is None and session.revision == 0
