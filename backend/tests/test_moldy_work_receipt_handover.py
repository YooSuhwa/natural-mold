"""An old tab can only read an existing work receipt in an unchanged generation."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.models.conversation_run_input import ConversationRunInput
from app.models.moldy import MoldyRequest
from tests.moldy_handover_support import (
    begin_work,
    check_costs,
    finish,
    pressure,
    rotate,
    summarize_once,
    transmit,
    unlink,
)
from tests.test_moldy_analytics_inputs import effects
from tests.test_moldy_self_task import WORK
from tests.test_moldy_sessions import configured as configured
from tests.test_moldy_summary_accounting import initial as initial
from tests.test_moldy_summary_accounting import main_run as main_run


@pytest.mark.parametrize("main_run", [True], indirect=True)
@pytest.mark.parametrize("action", ["start", "update", "update_ref", "mark_read", "cancel"])
async def test_equal_work_receipt_after_handover(
    db, client, main_run, configured, monkeypatch, action
):
    job, child, view = await begin_work(db, client, main_run, monkeypatch)
    await pressure(db, job)
    if action == "mark_read":
        await finish(db, child, configured)
        _, row, _ = await transmit(db, client, job, child)
        await summarize_once(db, client, job, row, configured)
    path = f"{WORK}/{view['work_id']}"
    opened = (await client.get(path)).json()
    if action == "start":
        url, body, key = WORK, main_run, "request_id"
    else:
        url, key = path + "/actions", "action_id"
        body = {
            "action": "update" if action == "update_ref" else action,
            "action_id": str(uuid4()),
            "main": main_run["main"],
            "expected_revision": opened["revision"],
            "step_id": opened["steps"][0]["step_id"],
        }
        if action == "update":
            body["change_text"] = "비교표에 날짜를 넣어 주세요."
        if action == "update_ref":
            rid = UUID(main_run["typed_args"]["instruction_ref"])
            row = (
                await db.scalars(
                    select(ConversationRunInput).where(ConversationRunInput.run_id == rid)
                )
            ).one()
            body["input_ref"] = {
                "run_id": str(rid),
                "input_id": str(row.id),
                "revision": row.revision,
            }
    accepted = await client.post(url, json=body)
    assert accepted.status_code == 200 and accepted.json()["work_id"] == view["work_id"]
    inside = await client.post(url, json=body)
    assert inside.status_code == 200 and inside.json() == accepted.json()
    ids = set(await db.scalars(select(MoldyRequest.id)))
    await rotate(db, client, main_run)
    previous = await effects(db)
    latest = (await client.get(path)).json()
    assert latest["steps"][0]["independent_job_id"] == str(job.id)
    restored = await client.post(url, json=body)
    fresh = await client.post(url, json={**body, key: str(uuid4())})
    altered = (
        {**body, "typed_args": {**body["typed_args"], "instruction_ref": str(uuid4())}}
        if action == "start"
        else {**body, "expected_revision": body["expected_revision"] + 1}
    )
    mismatch = await client.post(url, json=altered)
    assert fresh.status_code == mismatch.status_code == 409
    assert await effects(db) == previous
    assert len(set(await db.scalars(select(MoldyRequest.id))) - ids) == 1
    assert restored.status_code == 200, restored.text
    assert restored.json()["work_id"] == view["work_id"]
    assert restored.json()["revision"] == latest["revision"]
    if action in ("update", "update_ref"):
        assert restored.json()["receipt_id"] == accepted.json()["receipt_id"]
        changed = (
            {**body, "change_text": "완전히 다른 지시"}
            if action == "update"
            else {**body, "input_ref": {**body["input_ref"], "input_id": str(uuid4())}}
        )
        assert (await client.post(url, json=changed)).status_code == 409
    if action == "mark_read":
        assert restored.json()["read_at"] == accepted.json()["read_at"]
        await check_costs(client, job, 34)
    await unlink(db, job)
    denied = await client.post(url, json=body)
    assert denied.status_code == 404 and str(job.id) not in denied.text
    assert await effects(db) == previous
