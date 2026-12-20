"""Reopening a protected instruction cannot override cancellation or lost membership."""

from uuid import uuid4

import pytest
from sqlalchemy import select

from app.agent_runtime.model_input_receipt import text_digest
from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.organization import OrganizationMember
from app.models.web_change_receipt import WebChangeReceipt
from app.services.conversation_run_steers import claim_steers_for_model, verify_staged_steers
from tests.login_fixture import fixture_access, fixture_csrf
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_chat_steer_routes import enabled as enabled
from tests.test_conversation_gate_web_input_shapes import draft as draft
from tests.test_conversation_inbox import OWNER
from tests.test_web_changes import MARKER, _seed, edit


@pytest.mark.usefixtures("enabled", "detached_reader")
@pytest.mark.parametrize("reason", ["cancel", "revoke"])
async def test_reconnect_after_staging_an_edited_instruction(db, draft, raw_client, reason, caplog):
    async def reconnect():
        raw_client.cookies.clear()
        csrf = fixture_csrf(OWNER.user_id)
        raw_client.cookies.set(settings.cookie_name_access, await fixture_access(OWNER.user_id))
        raw_client.cookies.set(settings.cookie_name_csrf, csrf)
        raw_client.cookies.set(ACTIVE_ORG_COOKIE, str(OWNER.org_id))
        raw_client.headers["X-CSRF-Token"] = csrf

    await reconnect()
    cid = draft.id
    run, item = await _seed(raw_client, db, cid)
    root = f"/api/conversations/{cid}"
    url = f"{root}/run-inputs/{item}"
    changed = edit(uuid4(), item, "only for owner " + MARKER)
    promote = {"action_id": str(uuid4()), "expected_revision": 2, "target_run_id": str(run)}
    revised = await raw_client.patch(url, json=changed)
    assert revised.status_code == 200 and MARKER not in revised.text
    accepted = await raw_client.post(url + "/promote", json=promote)
    assert accepted.status_code == 200 and MARKER not in accepted.text
    await reconnect()
    replay = await raw_client.post(url + "/promote", json=promote)
    assert replay.status_code == 200 and replay.json() == accepted.json()
    paths = [root + "/steers", root + f"/runs/{run}/steers"]
    for path in paths:
        view = await raw_client.get(path)
        assert view.status_code == 200 and MARKER not in view.text
        assert [row["text"] for row in view.json()] == ["only for owner [이메일]"]
    (steer,) = await claim_steers_for_model(db, conversation_id=cid, run_id=run)
    sid = steer.id
    digest = text_digest(steer.text)
    await db.commit()

    async def verify():
        await verify_staged_steers(
            db, conversation_id=cid, run_id=run, staged={sid: (digest, digest)}
        )

    await verify()
    await db.commit()
    cancel = f"{root}/runs/{run}/cancel"
    if reason == "cancel":
        stopped = await raw_client.post(cancel)
        assert stopped.status_code == 200 and stopped.json()["status"] == "canceling"
        await reconnect()
        for path in paths:
            view = await raw_client.get(path)
            assert view.status_code == 200 and MARKER not in view.text
        with pytest.raises(GateRejected) as denied:
            await verify()
        assert denied.value.reason == GateReason.INVALID_ADMISSION
    else:
        await db.delete(await db.get_one(OrganizationMember, (OWNER.org_id, OWNER.user_id)))
        await db.commit()
        await reconnect()
        responses = [
            await raw_client.get(p) for p in (*paths, root + "/run-inputs", root + "/inbox")
        ]
        responses.extend(
            [
                await raw_client.patch(url, json=changed),
                await raw_client.post(url + "/promote", json=promote),
                await raw_client.post(cancel),
            ]
        )
        for response in responses:
            assert response.status_code in (403, 404), (
                response.request.url.path,
                response.status_code,
            )
            assert all(x not in response.text for x in (MARKER, "only for owner", str(sid)))
        with pytest.raises(AppError) as revoked:
            await verify()
        assert revoked.value.status == 403
    await db.rollback()
    assert bool((await db.get_one(ConversationRun, run)).cancel_requested_at) == (
        reason == "cancel"
    )
    rows = (await db.scalars(select(ConversationRunSteer))).all()
    assert len(rows) == 1 and rows[0].id == sid and rows[0].applied_at is None
    assert {str(k) for k in await db.scalars(select(WebChangeReceipt.action_id))} == {
        changed["action_id"],
        promote["action_id"],
    }
    assert MARKER not in caplog.text
