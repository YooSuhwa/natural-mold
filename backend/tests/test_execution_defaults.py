"""Exercise the unpatched default and the two opt-out layers."""

from uuid import uuid4

import pytest
from sqlalchemy import select

from app.authz.execution_mode import available
from app.config import settings
from app.feature_settings import CHAT_EXECUTION_CONTRACT, decide, stored_values
from app.models.execution_contract import ExecutionRequest
from app.models.organization import Organization, Tenant
from app.services import conversation_run_queue_service as queue
from tests.execution_contract.test_chat import CTX, submit
from tests.integration._seed import seed_conversation_with_agent


@pytest.mark.parametrize("tenant", [{}, {"kind": "personal"}, {"feature_defaults": "legacy"}])
def test_default_and_saved_company_override(tenant):
    assert decide(CHAT_EXECUTION_CONTRACT, stored_values(tenant)).value is True
    org = {"features": {CHAT_EXECUTION_CONTRACT: True}}
    saved = {**tenant, "features": {CHAT_EXECUTION_CONTRACT: False}}
    assert decide(CHAT_EXECUTION_CONTRACT, stored_values(saved, org)).value is False


def test_rollout_none_and_explicit_empty_are_distinct(monkeypatch):
    assert settings.execution_contract_mode == "enforce"
    assert settings.execution_contract_trials is None
    assert available(CTX.tenant_id, CTX.org_id)
    monkeypatch.setattr(settings, "execution_contract_trials", {})
    assert not available(CTX.tenant_id, CTX.org_id)
    monkeypatch.setattr(settings, "execution_contract_trials", {CTX.tenant_id: [CTX.org_id]})
    assert not available(CTX.tenant_id, uuid4())
    assert not available(uuid4(), CTX.org_id)


@pytest.mark.parametrize("company", [True, False])
async def test_admin_stop_affects_new_admission_but_does_not_rewrite_pinned_input(db, company):
    cid = await seed_conversation_with_agent()
    first = await submit(db, cid)
    assert first.execution_request_id
    await db.commit()
    owner = (
        await db.get(Tenant, CTX.tenant_id) if company else await db.get(Organization, CTX.org_id)
    )
    owner.settings = {**owner.settings, "features": {CHAT_EXECUTION_CONTRACT: False}}
    await db.commit()
    second = await submit(db, cid, key="next")
    assert second.execution_request_id is None
    await db.commit()
    bound = await queue.claim_next_input(db, conversation_id=cid, context=CTX)
    assert bound and bound.run.execution_contract_version == 1
    assert (await db.scalars(select(ExecutionRequest.request_id))).all() == [
        first.execution_request_id
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"mode": "off"},
        {"mode": "observe"},
        {"stopped": True},
        {"trials": {}},
        {"worker_version": 0},
    ],
)
def test_effective_display_distinguishes_operator_block_from_own_enabled(monkeypatch, change):
    from app.services.feature_settings_admin import _rows

    for key, value in change.items():
        monkeypatch.setattr(settings, "execution_contract_" + key, value)
    for rows in (
        _rows("company", stored_values({}), CTX.tenant_id),
        _rows("organization", stored_values({}), CTX.tenant_id, CTX.org_id),
    ):
        feature = next(row for row in rows if row.key == CHAT_EXECUTION_CONTRACT)
        assert feature.own and not feature.value and feature.reason == "operator_stop"
