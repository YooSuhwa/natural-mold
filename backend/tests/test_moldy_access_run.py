from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from sqlalchemy import func, select

from app.exceptions import AppError
from app.models.builder_session import BuilderSession
from app.models.conversation_run import ConversationRun
from app.models.message_attachment import MessageAttachment
from app.models.moldy import MoldyWork
from app.models.moldy_access import AccessInput
from app.models.user import User
from app.services import moldy_access_run as access
from app.services.auth_service import end_login
from app.services.conversation_resume_types import ResumePayload, SubmittedInterruptResponse
from app.services.conversation_run_queue_claim import claim_next_input
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_ag_ui_command_http import _body, _endpoint
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_moldy_access import accounts as accounts
from tests.test_moldy_access import apply, command, fresh, prepare
from tests.test_moldy_access import ready as ready
from tests.test_moldy_builder import BUILDS, draft
from tests.test_moldy_models import main_for, totals
from tests.test_moldy_self_task import WORK
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured

CTX = unit_context(TEST_USER_ID)


def send(home, *, legacy=False):
    cid = UUID(home["execution_conversation_id"])
    controls = {"main": main_for(home)}
    if not legacy:
        controls["accessRevision"] = home["access"]["revision"]
    return _endpoint(cid), {**_body(cid), "forwardedProps": {"moldy": controls}}


@pytest.fixture
async def queue(client, detached_reader, monkeypatch):
    wake = AsyncMock()
    monkeypatch.setattr("app.services.ag_ui_submission.wake_queued_start", wake)

    async def post(home, *, legacy=False):
        path, body = send(home, legacy=legacy)
        result = await client.post(path, json=body)
        assert result.status_code == 200, result.text
        wake.assert_awaited_once()
        return result

    return post


@pytest.mark.parametrize(
    "extra",
    [
        {"accessRevision": None},
        {"accessRevision": "abc"},
        {"accessRevision": 12},
        {"accessMode": "full"},
        {"access": "auto"},
        {"allowedActions": ["moldy_save_private_draft"]},
    ],
)
async def test_the_only_access_input_is_an_opaque_revision(db, client, ready, queue, extra):
    path, body = send(ready)
    body["forwardedProps"]["moldy"].update(extra)
    before = await totals(db)
    assert (await client.post(path, json=body)).status_code == 422
    assert before == await totals(db)
    assert await db.scalar(select(AccessInput.id)) is None


async def test_replay_after_downgrade_returns_only_the_original_receipt(db, ready, queue, client):
    first = await queue(ready)
    original = (await db.scalars(select(AccessInput))).one()
    assert original.revision == ready["access"]["revision"]
    assert original.effective == "standard" and original.grant_id is None
    limiting = await apply(client, command(ready))
    path, message = send(ready)
    before = await totals(db)
    repeat = await client.post(path, json=message)
    assert (
        repeat.status_code == 200
        and repeat.headers["x-moldy-message-id"] == first.headers["x-moldy-message-id"]
    )
    stale = await client.post(path, json={**message, "runId": "new"})
    assert stale.status_code == 409 and "ACCESS_CHANGED" in stale.text
    message["forwardedProps"]["moldy"]["accessRevision"] = limiting["revision"]
    assert (await client.post(path, json=message)).status_code == 409
    assert before == await totals(db)
    assert await db.scalar(select(func.count()).select_from(AccessInput)) == 1


async def test_legacy_cannot_use_full_or_skip_read_only(client, db, ready, queue):
    await apply(client, await prepare(client, ready))
    path, body = send(ready, legacy=True)
    assert (await client.post(path, json=body)).status_code == 409
    await apply(client, command(await fresh(client)))
    await queue(ready, legacy=True)
    row = (await db.scalars(select(AccessInput))).one()
    assert row.effective == "read_only" and not row.grant_id


@pytest.mark.parametrize("restore", [True, False])
async def test_restriction_survives_queue_claim_edit_and_branch(db, client, ready, queue, restore):
    await queue(ready)
    await apply(client, command(ready))
    if restore:
        await apply(client, command(await fresh(client), "standard"))
    cid = UUID(ready["execution_conversation_id"])
    claimed = await claim_next_input(db, conversation_id=cid, context=CTX)
    assert claimed
    run = claimed.run
    assert access.ceiling(run).input_id == claimed.input.id
    assert (await access.live(db, CTX, run)).mode == "read_only"
    current = await access.admit(
        db, CTX, cid, None, None, attachments=False, retry=claimed.input.id, internal=True
    )
    assert current.mode == "read_only"
    assert current.branch(run, attachments=False).mode == "read_only"
    with pytest.raises(AppError, match="읽기"):
        await access.require_main_action(db, CTX, "tool", run=run)


@pytest.mark.parametrize("withdraw", ["mode", "logout"])
async def test_session_grant_is_bound_to_direct_send_and_original_login(
    db, client, accounts, ready, queue, withdraw
):
    await apply(client, await prepare(client, ready))
    view = await fresh(client)
    accounts.reverse()
    path, body = send(view)
    assert (await client.post(path, json=body)).status_code == 409
    accounts.reverse()
    await queue(view)
    cid = UUID(view["execution_conversation_id"])
    claimed = await claim_next_input(db, conversation_id=cid, context=CTX)
    assert claimed
    run = claimed.run
    assert (await access.live(db, CTX, run, draft=True)).mode == "full"
    assert str(accounts[0]) not in str(run.metadata_json)
    await db.commit()
    if withdraw == "logout":
        member = await db.get_one(User, TEST_USER_ID)
        await end_login(db, TEST_USER_ID, member.session_version, accounts[0], None, None)
        await db.commit()
        accounts.reverse()
        assert (await fresh(client))["access"]["effective"] == "standard"
    else:
        await apply(client, command(await fresh(client), "standard"))
    assert (await access.live(db, CTX, run, draft=True)).mode == "standard"


@pytest.mark.parametrize("action", ["work", "builder"])
async def test_direct_changes_respect_read_only_with_no_writes(db, client, main_run, action):
    await apply(client, command(await fresh(client)))
    if action == "work":
        response = await client.post(WORK, json=main_run)
    else:
        response = await client.post(BUILDS, json=draft(main_run))
    assert response.status_code == 403 and "ACCESS_READ_ONLY" in response.text
    for table in (MoldyWork, BuilderSession):
        assert await db.scalar(select(table.id)) is None


async def test_main_upload_is_scoped_before_persistence(db, client, ready, tmp_path, monkeypatch):
    monkeypatch.setattr("app.routers.uploads.settings.upload_dir", str(tmp_path))
    await apply(client, command(ready))
    current = await fresh(client)
    files = {"file": ("story.txt", b"public", "text/plain")}
    for view, status in ((ready, 409), (current, 403)):
        data = {
            "moldy_conversation_id": view["execution_conversation_id"],
            "moldy_access_revision": view["access"]["revision"],
        }
        response = await client.post("/api/uploads", data=data, files=files)
        assert response.status_code == status, response.text
    assert not list(tmp_path.iterdir())
    assert not await db.scalar(select(MessageAttachment.id))
    generic = await client.post("/api/uploads", files=files)
    assert generic.status_code == 201, generic.text
    assert await db.scalar(select(MessageAttachment.id))


@pytest.mark.parametrize(
    ("decisions", "blocked"),
    [
        ([{"type": "approve"}], True),
        ([{"type": "reject"}, {"type": "edit"}], True),
        ([{"type": "reject"}], False),
        ([{"type": "respond", "message": "skip"}], False),
        ([{"type": "respond", "message": "retry"}], True),
    ],
)
async def test_restriction_accepts_only_refusal_of_writes(db, client, main_run, decisions, blocked):
    run = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    await apply(client, command(await fresh(client)))
    entry = SubmittedInterruptResponse("stop", (), {"decisions": decisions})
    resume = ResumePayload({}, None, (entry,))
    if blocked:
        with pytest.raises(AppError) as exc:
            await access.guard_resume(db, CTX, run, resume)
        assert exc.value.code == "ACCESS_READ_ONLY"
    else:
        await access.guard_resume(db, CTX, run, resume)
