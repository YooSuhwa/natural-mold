from uuid import uuid4

import pytest
from sqlalchemy import select

from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from tests.test_ag_ui_command_http import _endpoint
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_moldy_admission import seed_main
from tests.test_web_changes import edit


async def test_retry_with_a_new_user_message_does_not_submit_an_input(db, client, detached_reader):
    ctx, body = await seed_main(db)
    body["forwardedProps"]["moldy"].update(operation="retry", retryInputId=str(uuid4()))
    response = await client.post(_endpoint(ctx.execution_conversation_id), json=body)
    assert response.status_code == 422, response.text
    assert not await db.scalar(select(ConversationRunInput.id))


@pytest.mark.parametrize("operation", ["edit", "steer"])
async def test_main_change_replay_requires_the_same_scope_and_revision(
    db, client, detached_reader, operation
):
    ctx, body = await seed_main(db)
    main = body["forwardedProps"]["moldy"]["main"]
    cid = ctx.execution_conversation_id
    run = (await db.scalars(select(ConversationRun))).one()
    key = uuid4()
    if operation == "edit":
        queued = await client.post(_endpoint(cid), json=body)
        assert queued.status_code == 200, queued.text
        item = (await db.scalars(select(ConversationRunInput))).one()
        url = f"/api/conversations/{cid}/run-inputs/{item.id}"

        async def submit(target, text):
            change = edit(key, item.id, text)
            if target is not None:
                change["main"] = target
            return await client.patch(url, json=change)
    else:

        async def submit(target, text):
            data = {
                "operation": "steer",
                "requestId": str(key),
                "targetRunId": str(run.id),
                "text": text,
                "queueIfCompleted": False,
            }
            if target is not None:
                data["main"] = target
            return await client.post(
                _endpoint(cid),
                json={
                    **body,
                    "runId": f"mctl1:steer:{key}",
                    "messages": [],
                    "tools": [],
                    "context": [],
                    "state": {},
                    "forwardedProps": {"moldy": data},
                },
            )

    assert (await submit(None, "change")).status_code == 422
    stale = await submit({**main, "context_revision": 2}, "change")
    assert stale.status_code == 409, stale.text
    for _ in range(2):
        res = await submit(main, "change")
        assert res.status_code == 200, res.text
        if operation == "edit":
            assert res.json()["revision"] == 2
    assert (await submit(main, "changed")).status_code == 409
    if operation == "steer":
        assert (await db.scalars(select(ConversationRunSteer))).one().text == "change"


async def test_main_queue_transfer_requires_an_explicit_current_target(db, client, detached_reader):
    ctx, body = await seed_main(db)
    main = body["forwardedProps"]["moldy"]["main"]
    run = (await db.scalars(select(ConversationRun))).one()
    cid = ctx.execution_conversation_id
    response = await client.post(_endpoint(cid), json=body)
    assert response.status_code == 200, response.text
    item = (await db.scalars(select(ConversationRunInput))).one()
    url = f"/api/conversations/{cid}/run-inputs/{item.id}/promote"
    transfer = {"main": main, "expected_revision": 1, "action_id": str(uuid4())}
    assert (await client.post(url, json=transfer)).status_code == 422
    assert (
        await client.post(url, json={**transfer, "expected_predecessor_run_id": None})
    ).status_code == 409
    assert (
        await client.post(url, json={**transfer, "expected_predecessor_run_id": str(uuid4())})
    ).status_code == 409
    await db.refresh(run)
    await db.refresh(item)
    assert run.status == "running" and item.status == "pending" and item.revision == 1
    transfer["target_run_id"] = str(run.id)
    assert (
        await client.post(url, json={**transfer, "expected_predecessor_run_id": None})
    ).status_code == 422
    for _ in range(2):
        res = await client.post(url, json=transfer)
        assert res.status_code == 200, res.text
        assert res.json()["status"] == "canceled"
    assert (await db.scalars(select(ConversationRunSteer))).one().run_id == run.id


async def test_main_queue_exposes_only_supported_actions_and_exact_predecessor(
    db, client, detached_reader, monkeypatch
):
    from app.config import settings

    ctx, body = await seed_main(db)
    cid = ctx.execution_conversation_id
    run = (await db.scalars(select(ConversationRun))).one()
    assert (await client.post(_endpoint(cid), json=body)).status_code == 200

    async def first():
        res = await client.get(f"/api/conversations/{cid}/run-inputs")
        assert res.status_code == 200
        return res.json()["items"][0]

    row = await first()
    assert row["protected_text_actions"] == ["queue_edit", "promote", "apply"]
    assert row["expected_predecessor_run_id"] == str(run.id)
    monkeypatch.setattr(settings, "chat_steer_enabled", False)
    assert (await first())["protected_text_actions"] == ["queue_edit", "promote"]
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    assert (await first())["protected_text_actions"] == []
