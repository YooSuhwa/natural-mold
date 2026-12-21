import json
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.approvals.moldy_access import (
    DRAFT,
    DRAFT_DESTINATION,
    DRAFT_VERSION,
    draft_decision,
    intersect,
)
from app.approvals.tool_modes import ToolApprovalPlan
from app.chat_recovery.receipts import ToolDispatch, ToolRecoveryBlocked, reserve_dispatch
from app.exceptions import ConflictError
from app.models.conversation_run import ConversationRun
from app.models.moldy_access import AccessPreference, AccessSession, PrivateDraft
from app.schemas.moldy import MainContext
from app.services.moldy_access import GRANT_TTL, PREVIEW_TTL
from app.services.moldy_access_run import KEY, Ceiling, draft_mode
from app.services.moldy_drafts import store_locked
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_moldy_access import ACCESS, PREVIEW, fresh, prepare, scope
from tests.test_moldy_access import accounts as accounts
from tests.test_moldy_access import ready as ready
from tests.test_moldy_access_policy import RELAXED
from tests.test_moldy_access_run import CTX
from tests.test_moldy_access_run import queue as queue
from tests.test_moldy_access_runtime import claimed_main as claimed_main
from tests.test_moldy_sessions import configured as configured

SAMPLES = json.loads(
    (Path(__file__).parent / "fixtures" / "moldy-main-access.v1.json").read_text(encoding="utf-8")
)


def test_no_device_is_selected_by_account_or_model_choice():
    assert SAMPLES["version"] == 1
    assert SAMPLES["run_metadata"] == KEY
    assert SAMPLES["client"]["access"] == "standard"
    assert SAMPLES["client"]["selected_device"] is None
    assert SAMPLES["client"]["granted_files"] == []
    assert SAMPLES["grant"] == {
        "action_id": DRAFT,
        "action_version": DRAFT_VERSION,
        "destination": DRAFT_DESTINATION,
        "preview_seconds": PREVIEW_TTL.total_seconds(),
        "expires_seconds": GRANT_TTL.total_seconds(),
    }


@pytest.mark.parametrize("case", SAMPLES["evaluation"], ids=lambda c: c["case"])
def test_a_new_mode_never_retroactively_lifts_a_pending_command(case):
    current = intersect(case["requested"], case["current"], same_grant=case["same_grant"])
    decision = draft_decision(ToolApprovalPlan("chat", company=RELAXED))
    assert decision.for_mode(current).for_arguments({"text": "Sample"}) == case["decision"]


@pytest.mark.parametrize("case", SAMPLES["runs"], ids=lambda c: c["case"])
def test_web_grants_are_not_inherited_as_runtime_authority(case):
    pin = Ceiling(mode="full", preference=uuid4(), input_id=uuid4())
    run = ConversationRun(
        run_source=case["run_source"],
        source=case["source"],
        execution_contract_version=SAMPLES["version"],
        parent_run_id=uuid4() if case["has_parent"] else None,
        metadata_json={
            KEY: pin.model_dump(mode="json"),
            "moldy_platform_read": MainContext.model_validate(SAMPLES["main"]).model_dump(
                mode="json"
            ),
            "moldy_main_tools_v1": True,
            "queue_input_id": str(pin.input_id),
        },
    )
    assert draft_mode(run) == case["draft_mode"]
    if case["case"] == "direct":
        run.metadata_json = {**(run.metadata_json or {}), "queue_input_id": str(uuid4())}
        assert draft_mode(run) is None
        run.metadata_json = {**(run.metadata_json or {}), "queue_input_id": str(pin.input_id)}
    run.execution_contract_version = 2
    assert draft_mode(run) is None


async def test_future_targets_need_their_own_approval(db, client, ready):
    assert ready["capabilities"][SAMPLES["capability"]]
    choices = SAMPLES["destinations"]
    assert {c["stage"] for c in choices} == {"F", "R2", "R3"}
    grant = await prepare(client, ready)
    for item in choices:
        assert item["web_grant"] is False
        path = item["path"]
        if path != "chat":
            verdict = draft_decision(ToolApprovalPlan(path, company=RELAXED))
            assert not verdict.eligible and verdict.for_mode("full") == verdict.existing
        for payload in ({"action_ids": [item["action"]]}, {item["extra"]: "sample"}):
            preview = {**scope(ready), "action_ids": [DRAFT], **payload}
            assert (await client.post(PREVIEW, json=preview)).status_code == 422
            assert (await client.put(ACCESS, json={**grant, **payload})).status_code == 422
    assert (await fresh(client))["access"] == ready["access"]
    assert await db.scalar(select(func.count()).select_from(AccessSession)) == 1
    assert await db.scalar(select(AccessSession.confirmed_at)) is None
    assert await db.scalar(select(func.count()).select_from(PrivateDraft)) == 0


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_recovery_uses_a_receipt_or_stops(db, claimed_main):
    expected = {item["event"]: item["expected"] for item in SAMPLES["recovery"]}
    assert set(expected) == {"same-command", "different-payload", "unconfirmed"}
    _, fence = claimed_main
    pref = (await db.scalars(select(AccessPreference))).one()
    command = uuid4()
    result = await store_locked(db, CTX, pref, command, "sample")
    await db.commit()
    replay = await store_locked(db, CTX, pref, command, "sample")
    assert replay == result and expected["same-command"] == "receipt"
    with pytest.raises(ConflictError) as mismatch:
        await store_locked(db, CTX, pref, command, "changed")
    assert mismatch.value.code == "MOLDY_REQUEST_CONFLICT"
    assert expected["different-payload"] == "conflict"
    await db.commit()
    other = ToolDispatch("pending-save", DRAFT, "b" * 64, False)
    assert await reserve_dispatch(fence, other) is None
    with pytest.raises(ToolRecoveryBlocked) as error:
        await reserve_dispatch(fence, other)
    assert error.value.code == expected["unconfirmed"]
    count = await db.scalar(select(func.count()).select_from(PrivateDraft))
    assert count == 1 and all(row["new_writes"] == 0 for row in SAMPLES["recovery"])
