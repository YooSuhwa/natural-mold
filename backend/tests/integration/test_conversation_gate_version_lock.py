"""First Inbox write revalidates detached policy versions under the receipt lock."""

from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.authz.organization_execution_proof import live_proof
from app.config import settings
from app.conversation_gate import policy
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import Admitted, admit
from app.conversation_runs.inbox import UserMessage, inbox_gate_value, post_to_inbox
from app.database import tenant_session
from app.guardrails.rules import RuleSet
from app.models import ConversationRunInput, Tenant
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.guardrail_template import GuardrailTemplate, GuardrailTemplateVersion
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services.ag_ui_commands import bind_command, find_or_reserve
from tests.authz.i06_rls_lab import RlsLab
from tests.authz.test_ag_ui_command_receipt_integration import actor
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions


def _block_rule(entity: str) -> dict[str, object]:
    return {
        "id": "sensitive",
        "stages": ["input"],
        "packs": ["common"],
        "entities": [entity],
        "action": "block",
    }


def _publish_template(lab: RlsLab, tenant_id: UUID, template_id: UUID) -> None:
    config = ConversationGateConfig(web_mode="enforce", prohibit_original=True)
    with lab.admin.begin() as writer:
        writer.execute(
            sa.insert(GuardrailTemplate).values(
                id=template_id,
                tenant_id=tenant_id,
                name=template_id.hex,
                status="published",
                published_version=1,
                draft_rules=[_block_rule("EMAIL")],
            )
        )
        writer.execute(
            sa.insert(GuardrailTemplateVersion).values(
                tenant_id=tenant_id,
                template_id=template_id,
                version=1,
                rules=[_block_rule("EMAIL")],
            )
        )
        writer.execute(
            sa.update(Tenant)
            .where(Tenant.id == tenant_id)
            .values(
                settings={
                    SETTINGS_KEY: config.model_dump(mode="json"),
                    WEB_PUBLISHED_KEY: True,
                    "guardrails": {
                        "mode": "enforced",
                        "default_template": f"company:{template_id}",
                    },
                }
            )
        )


@pytest.mark.parametrize("change", ["company", "template"])
async def test_first_write_requires_current_pin_and_holds_it_through_commit(
    lab: RlsLab,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    owner = actor(lab, lab.tenant_a)
    context = owner.context
    template_id = uuid4()
    _publish_template(lab, context.tenant_id, template_id)
    post = UserMessage(
        owner.conversation,
        context,
        "safe-request",
        {"messages": [{"role": "user", "id": "question", "content": "ordinary question"}]},
        [],
    )
    read_rules = policy.template_rules

    async def read_before_reservation(
        db: AsyncSession,
        tenant_id: UUID,
        ref: str,
        *,
        refresh: bool = False,
    ) -> RuleSet | None:
        assert live_proof(db) is None, "A locked gate lookup reread the whole template"
        return await read_rules(db, tenant_id, ref, refresh=refresh)

    monkeypatch.setattr(policy, "template_rules", read_before_reservation)
    if change == "company":
        with lab.admin.connect() as reader:
            values = reader.execute(
                sa.select(Tenant.settings).where(Tenant.id == context.tenant_id)
            ).scalar_one()
        saved_config = values[SETTINGS_KEY]
        assert isinstance(saved_config, dict)
        publish = (
            sa.update(Tenant)
            .where(Tenant.id == context.tenant_id)
            .values(
                settings={
                    **values,
                    SETTINGS_KEY: {**saved_config, "on_detection": "block"},
                },
                updated_at=sa.func.clock_timestamp(),
            )
        )
    else:
        publish = (
            sa.update(GuardrailTemplate)
            .where(GuardrailTemplate.id == template_id)
            .values(published_version=2)
        )
    queued_ids = sa.select(ConversationRunInput.id).where(
        ConversationRunInput.conversation_id == owner.conversation
    )
    receipt_ids = sa.select(AgUiCommandReceipt.input_id).where(
        AgUiCommandReceipt.conversation_id == owner.conversation
    )

    async def detached_inspection() -> tuple[policy.GatePolicy, Admitted]:
        async with tenant_session(context, maker=sessions) as reader:
            current = await policy.current_web_ingress_policy(reader, context.tenant_id)
        safe, proof = await admit(current, *inbox_gate_value(post))
        assert safe["input_payload"] == post.input_payload and not reader.in_transaction()
        return current, proof

    async with tenant_session(context, maker=sessions) as db:
        stale, old_proof = await detached_inspection()
        with lab.admin.begin() as writer:
            if change == "template":
                writer.execute(
                    sa.insert(GuardrailTemplateVersion).values(
                        tenant_id=context.tenant_id,
                        template_id=template_id,
                        version=2,
                        rules=[_block_rule("IP")],
                    )
                )
            writer.execute(publish)
        await find_or_reserve(
            db, context, owner.conversation, "web-turn", "1" * 64, prohibit_original=True
        )
        assert live_proof(db) is not None
        with pytest.raises(GateRejected) as refused:
            await post_to_inbox(db, post, admitted=old_proof, policy_version=stale.version)
        assert refused.value.reason == GateReason.STALE_POLICY
        assert (await db.scalars(queued_ids)).all() == []
        assert (await db.scalars(receipt_ids)).all() == []
        await db.rollback()

        current, new_proof = await detached_inspection()
        assert current.version != stale.version
        assert (current.tenant_etag == stale.tenant_etag) is (change == "template")
        admission = await find_or_reserve(
            db, context, owner.conversation, "web-turn", "1" * 64, prohibit_original=True
        )
        assert admission.existing is None and live_proof(db) is not None
        receipt = await post_to_inbox(db, post, admitted=new_proof, policy_version=current.version)
        assert receipt.created and receipt.queued.admission_policy_version == current.version
        accepted = receipt.queued.id
        await bind_command(db, admission, input_id=accepted)
        with lab.admin.begin() as writer:
            writer.execute(sa.text("SET LOCAL lock_timeout='150ms'"))
            with pytest.raises(OperationalError) as waiting:
                writer.execute(publish)
            assert getattr(waiting.value.orig, "sqlstate", None) == "55P03"
        await db.commit()
        assert (await db.scalars(queued_ids)).all() == [accepted]
        assert (await db.scalars(receipt_ids)).all() == [accepted]
