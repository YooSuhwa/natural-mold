"""Two web tabs, one receipt and an independent worker under forced RLS."""

import asyncio
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database import tenant_session
from app.models import ConversationRunInput, WebChangeReceipt
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_queue_mutations import edit_pending_input
from tests.authz.i06_rls_lab import RlsLab
from tests.authz.test_ag_ui_command_receipt_integration import (
    Actor,
)
from tests.authz.test_ag_ui_command_receipt_integration import (
    lab as lab,
)
from tests.authz.test_ag_ui_command_receipt_integration import (
    sessions as sessions,
)
from tests.integration.test_conversation_gate_protected_retry import (
    _publish,
    _submit,
)
from tests.integration.test_conversation_gate_protected_retry import (
    owner as owner,
)


@pytest.mark.parametrize("suffix", ["", " 자료만 사용해 주세요."])
@pytest.mark.parametrize("same_key", [True, False])
async def test_concurrent_revisions_and_receipt_visibility(
    lab: RlsLab,
    owner: Actor,
    sessions: async_sessionmaker[AsyncSession],
    same_key: bool,
    suffix: str,
) -> None:
    ctx = owner.context
    _publish(lab, ctx.tenant_id, "enforce")
    async with tenant_session(ctx, maker=sessions) as db:
        created = await _submit(db, owner, "queued-change")
        assert created.input_id
        item = created.input_id

    expected = [{"role": "user", "id": str(item), "content": "[이메일]" + suffix}]

    async def tab(key: UUID) -> int:
        async with tenant_session(ctx, maker=sessions) as db:
            try:
                result = await edit_pending_input(
                    db,
                    conversation_id=owner.conversation,
                    input_id=item,
                    context=ctx,
                    expected_revision=1,
                    action_id=key,
                    input_payload={
                        "messages": [
                            {
                                "role": "user",
                                "id": str(item),
                                "content": "edit@example.invalid" + suffix,
                            }
                        ]
                    },
                )
                assert result.revision == 2 and "edit@example.invalid" not in str(
                    result.input_payload
                )
                assert result.input_payload["messages"] == expected
                await db.commit()
                return 200
            except HTTPException as exc:
                return exc.status_code

    key = uuid4()
    assert sorted(await asyncio.gather(tab(key), tab(key if same_key else uuid4()))) == [
        200,
        200 if same_key else 409,
    ]
    query = sa.select(WebChangeReceipt).where(
        WebChangeReceipt.conversation_id == owner.conversation
    )
    for other in (
        replace(ctx, user_id=uuid4()),
        replace(ctx, org_id=uuid4()),
        replace(ctx, tenant_id=lab.tenant_b),
    ):
        async with tenant_session(other, maker=sessions) as db:
            assert await db.scalar(query) is None
    async with tenant_session(ctx, maker=sessions) as db:
        (receipt,) = (await db.scalars(query)).all()
        assert receipt.input_id == item and receipt.revision == 2
        with pytest.raises(DBAPIError, match="web change verification required"):
            await db.execute(
                sa.update(ConversationRunInput)
                .where(ConversationRunInput.id == item)
                .values(status="claimed")
            )
        await db.rollback()
    async with tenant_session(ctx, maker=sessions) as db:
        claimed = await claim_next_input(db, context=ctx, conversation_id=owner.conversation)
        assert claimed and claimed.input.id == item
        assert claimed.input.input_payload["messages"] == expected
        await db.commit()


async def test_policy_change_while_scanning_preserves_pending_text(
    lab: RlsLab,
    owner: Actor,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from collections.abc import Sequence

    from app.conversation_gate import ingress
    from app.conversation_gate.decisions import GateReason, GateRejected
    from app.guardrails.detectors import Finding, detect

    ctx = owner.context
    _publish(lab, ctx.tenant_id, "enforce")
    async with tenant_session(ctx, maker=sessions) as db:
        created = await _submit(db, owner, "scan-race")
        item = created.input_id
        assert item
        seen = False

        def publish_during_scan(text: str, packs: Sequence[str]) -> list[Finding]:
            nonlocal seen
            assert not db.in_transaction()
            if not seen:
                _publish(lab, ctx.tenant_id, "enforce")
                seen = True
            return detect(text, packs)

        monkeypatch.setattr(ingress, "detect", publish_during_scan)
        with pytest.raises(GateRejected) as stale:
            await edit_pending_input(
                db,
                conversation_id=owner.conversation,
                input_id=item,
                context=ctx,
                expected_revision=1,
                action_id=uuid4(),
                input_payload={
                    "messages": [{"id": str(item), "role": "user", "content": "changed"}]
                },
            )
        assert seen and stale.value.reason == GateReason.STALE_POLICY
        row = await db.get(ConversationRunInput, item, populate_existing=True)
        assert row and row.revision == 1 and row.status == "pending"
        assert not row.web_change_id and "changed" not in str(row.input_payload)
        assert not await db.scalar(sa.select(WebChangeReceipt))


async def test_worker_receipt_scope_ends_with_each_transaction(
    lab: RlsLab,
    owner: Actor,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime.chat_steer_model_delivery import steer_message_id
    from app.config import settings
    from app.conversation_gate.decisions import GateRejected
    from app.database import SessionTenant
    from app.guardrails.pinning import queue_admission_policy
    from app.schemas.conversation_run_steer import ConversationRunSteerCreate
    from app.services.ag_ui_history_input_ids import is_receipted_input
    from app.services.conversation_run_state import transition_run
    from app.services.conversation_run_steers import claim_steers_for_model, submit_user_steer
    from tests.test_chat_steer_routes import company_default_on

    ctx, cid = owner.context, owner.conversation
    monkeypatch.setattr(settings, "chat_steer_enabled", True)
    company_default_on(monkeypatch)
    _publish(lab, ctx.tenant_id, "enforce")
    worker = SessionTenant(ctx.tenant_id)
    marker = sa.text("SELECT nullif(current_setting('app.web_change_worker', true),'')")
    async with tenant_session(ctx, maker=sessions) as db:
        item = (await _submit(db, owner, "worker-scope")).input_id
        assert item is not None
        await edit_pending_input(
            db,
            conversation_id=cid,
            input_id=item,
            context=ctx,
            expected_revision=1,
            action_id=uuid4(),
            input_payload={
                "messages": [{"id": str(item), "role": "user", "content": "queue@example.invalid"}]
            },
        )
        await db.commit()
    async with tenant_session(worker, maker=sessions) as db:
        queued = await db.get_one(ConversationRunInput, item)
        queued.checkpoint_id = "wrong-branch"
        with db.no_autoflush, pytest.raises(GateRejected):
            await queue_admission_policy(db, queued, ctx, conversation_source="ui")
        assert await db.scalar(marker) is None
        await db.rollback()
    async with tenant_session(worker, maker=sessions) as db:
        assert await db.scalar(marker) is None
        claimed = await claim_next_input(db, context=ctx, conversation_id=cid)
        assert claimed and claimed.input.id == item
        assert await db.scalar(marker) == "1"
        await transition_run(db, claimed.run, "running", worker_instance_id="test")
        rid = claimed.run.id
        await db.commit()
        assert await db.scalar(marker) is None
    async with tenant_session(ctx, maker=sessions) as db:
        result = await submit_user_steer(
            db,
            cid,
            rid,
            ctx,
            ConversationRunSteerCreate(client_request_id=uuid4(), text="steer@example.invalid"),
        )
        assert result.text == "[이메일]"
        message_id = UUID(steer_message_id(result.id))
        assert not await is_receipted_input(db, ctx, cid, message_id)
    for commit in (False, True):
        async with tenant_session(worker, maker=sessions) as db:
            assert await db.scalar(marker) is None
            (row,) = await claim_steers_for_model(db, conversation_id=cid, run_id=rid)
            assert row.id == result.id and row.text == result.text
            assert await db.scalar(marker) == "1"
            assert await db.scalar(sa.select(WebChangeReceipt)) is None
            if commit:
                await db.commit()
            else:
                await db.rollback()
            assert await db.scalar(marker) is None
        async with tenant_session(ctx, maker=sessions) as reader:
            assert await is_receipted_input(reader, ctx, cid, message_id) is commit
            assert not await is_receipted_input(
                reader, replace(ctx, user_id=uuid4()), cid, message_id
            )
    async with tenant_session(worker, maker=sessions) as db:
        assert not await claim_steers_for_model(db, conversation_id=cid, run_id=rid)
        assert await db.scalar(marker) is None


async def test_membership_removed_during_inspection_cannot_edit(
    lab: RlsLab,
    owner: Actor,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from collections.abc import Sequence

    from app.conversation_gate import ingress
    from app.exceptions import AppError
    from app.guardrails.detectors import Finding, detect
    from app.models.organization import OrganizationMember

    ctx = owner.context
    _publish(lab, ctx.tenant_id, "enforce")
    async with tenant_session(ctx, maker=sessions) as db:
        item = (await _submit(db, owner, "membership-race")).input_id
        assert item
        removed = False

        def revoke(text: str, packs: Sequence[str]) -> list[Finding]:
            nonlocal removed
            if not removed:
                assert not db.in_transaction()
                with lab.admin.begin() as admin:
                    admin.execute(
                        sa.update(OrganizationMember)
                        .where(
                            OrganizationMember.org_id == ctx.org_id,
                            OrganizationMember.user_id == ctx.user_id,
                        )
                        .values(status="removed")
                    )
                removed = True
            return detect(text, packs)

        monkeypatch.setattr(ingress, "detect", revoke)
        with pytest.raises((AppError, HTTPException)) as denied:
            await edit_pending_input(
                db,
                conversation_id=owner.conversation,
                input_id=item,
                context=ctx,
                expected_revision=1,
                action_id=uuid4(),
                input_payload={
                    "messages": [{"id": str(item), "role": "user", "content": "changed"}]
                },
            )
        assert removed
        exc = denied.value
        assert (exc.status if isinstance(exc, AppError) else exc.status_code) == 404
        await db.rollback()
    with lab.admin.begin() as admin:
        assert (
            admin.scalar(
                sa.select(ConversationRunInput.revision).where(ConversationRunInput.id == item)
            )
            == 1
        )
        assert not admin.scalar(
            sa.select(WebChangeReceipt.action_id).where(WebChangeReceipt.input_id == item)
        )
