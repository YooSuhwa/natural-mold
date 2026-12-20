"""A typed UUID is untrusted. A server-issued result notice has independent receipts."""

from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete

from app.async_tasks.results import deliver_result
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.history_ids import checked_history_input_id, historical_input_scope
from app.conversation_gate.policy import GatePolicy
from app.conversation_runs import inbox
from app.models.moldy import MoldyDelivery
from app.services.ag_ui_history_input_ids import is_receipted_input
from app.services.conversation_run_queue_claim import claim_next_input
from tests.test_conversation_inbox import OWNER
from tests.test_moldy_returns import ended as ended
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured

NOTICE = UUID("a04356d7-1e6c-412d-8722-17907450d6f4")


@pytest.mark.parametrize("ended", ["enforce"], indirect=True)
async def test_numeric_collision_needs_the_same_owned_claim_run_and_delivery(
    db, ended, monkeypatch
):
    policy = GatePolicy(OWNER.tenant_id, "enforce", prohibit_original=True, surface="web_chat")
    cid = ended.parent_conversation_id

    def legacy_notice(*, steer: bool) -> UUID:
        assert not steer
        return NOTICE

    monkeypatch.setattr(inbox, "new_inbox_id", legacy_notice)
    receipt = await deliver_result(db, ended, OWNER)
    assert receipt and receipt.input and receipt.input.id == NOTICE
    await db.commit()

    async def prove(value: UUID) -> bool:
        return await is_receipted_input(db, OWNER, cid, value)

    with pytest.raises(GateRejected):
        await checked_history_input_id(policy, str(NOTICE), direction="ingress")
    assert not await prove(NOTICE)
    claimed = await claim_next_input(db, conversation_id=cid, context=OWNER)
    assert claimed and claimed.run.metadata_json
    await db.commit()
    assert await prove(NOTICE)
    for other in (
        replace(OWNER, user_id=uuid4()),
        replace(OWNER, org_id=uuid4()),
        replace(OWNER, tenant_id=uuid4()),
    ):
        assert not await is_receipted_input(db, other, cid, NOTICE)
    assert not await is_receipted_input(db, OWNER, uuid4(), NOTICE)
    assert not await prove(uuid4())
    with historical_input_scope(prove, tenant_id=OWNER.tenant_id):
        assert await checked_history_input_id(policy, str(NOTICE), direction="ingress") == str(
            NOTICE
        )
        assert await checked_history_input_id(policy, str(NOTICE), direction="egress") == str(
            NOTICE
        )
        for key in [
            str(NOTICE).replace("a043", "b043"),
            str(NOTICE).upper(),
            "test@example.invalid",
        ]:
            with pytest.raises(GateRejected):
                await checked_history_input_id(policy, key, direction="egress")
    original = claimed.run.metadata_json
    claimed.run.metadata_json = {**original, "moldy_result_notice": str(uuid4())}
    await db.flush()
    assert not await prove(NOTICE)
    claimed.run.metadata_json = original
    await db.flush()
    assert await prove(NOTICE)
    await db.execute(delete(MoldyDelivery).where(MoldyDelivery.receipt == NOTICE))
    await db.flush()
    with historical_input_scope(prove, tenant_id=OWNER.tenant_id), pytest.raises(GateRejected):
        await checked_history_input_id(policy, str(NOTICE), direction="ingress")
