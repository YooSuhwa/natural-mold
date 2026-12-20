from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.credentials import service
from app.credentials.creation import CredentialCreation
from app.models.agent_trigger import AgentTrigger
from app.services import moldy_briefings as briefing
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured

URL = "/api/moldy/briefings"


@pytest.fixture
async def account(db, main_run, monkeypatch):
    cred = await service.create(
        db,
        CredentialCreation(
            definition_key="google_calendar_read_oauth2",
            name="개인",
            data={"client_id": "example", "client_secret": "fixture"},
        ),
        unit_context(TEST_USER_ID),
    )
    cred.status = "active"
    await db.commit()

    def provider(request):
        assert request.method == "GET" and request.url.host == "www.googleapis.com"
        if request.url.path.endswith("calendarList"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"id": "primary", "summary": "Work", "accessRole": "owner"},
                        {"id": "hidden", "summary": "Hidden", "accessRole": "freeBusyReader"},
                    ]
                },
            )
        assert request.url.path.endswith("/primary/events")
        return httpx.Response(200, json={"items": []})

    @asynccontextmanager
    async def reader(db, ctx, cid, *, expected_revision=None):
        if expected_revision is not None:
            assert expected_revision == cred.connection_revision
        assert cid == cred.id
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            yield client

    monkeypatch.setattr(briefing, "calendar_reader", reader)
    return cred


def command(main, operation, **args):
    return {
        "main": main["main"],
        "conversation_id": main["conversation_id"],
        "request_id": str(uuid4()),
        "operation": operation,
        **args,
    }


async def preview(client, main, account):
    response = await client.post(
        URL, json=command(main, "calendars", credential_id=str(account.id))
    )
    assert response.status_code == 200, response.text
    choices = response.json()["calendars"]
    assert len(choices) == 1 and choices[0]["label"] == "Work"
    assert "primary" not in response.text
    plan = {
        "credential_id": str(account.id),
        "calendar_ref": choices[0]["ref"],
        "timezone": "Asia/Seoul",
        "local_time": "09:00",
        "recurrence": "weekdays",
    }
    req = command(main, "preview", plan=plan)
    card = await client.post(URL, json=req)
    assert card.status_code == 200, card.text
    assert (await client.post(URL, json=req)).json() == card.json()
    assert (
        datetime.now(UTC)
        < datetime.fromisoformat(card.json()["next_at"])
        < datetime.fromisoformat(card.json()["following_at"])
    )
    return command(main, "confirm", plan=plan, confirmation_id=card.json()["confirmation_id"])


async def test_scope_reject_replay_pause_and_resume(db, client, main_run, account):
    confirm = await preview(client, main_run, account)
    assert not await db.scalar(select(AgentTrigger.id))
    assert (
        await client.post(URL, json={**confirm, "plan": {**confirm["plan"], "local_time": "12:00"}})
    ).status_code == 409
    assert not await db.scalar(select(AgentTrigger.id))
    res = await client.post(URL, json=confirm)
    assert res.status_code == 200, res.text
    (row,) = res.json()["briefings"]
    assert row["revision"] == 1 and row["active"]
    assert (await client.post(URL, json=confirm)).json()["briefings"] == [row]
    saved = (await db.scalars(select(AgentTrigger))).one()
    assert saved.input_message == "calendar.read"
    assert saved.conversation_policy == "new_per_run" and saved.approval_policy == "blocked"
    pause = command(main_run, "pause", revision=1, trigger_id=str(saved.id))
    response = await client.post(URL, json=pause)
    assert response.status_code == 200, response.text
    (paused,) = response.json()["briefings"]
    assert not paused["active"] and paused["revision"] == 2 and paused["next_at"] is None
    assert (await client.post(URL, json={**pause, "request_id": str(uuid4())})).status_code == 409
    assert (await client.post(URL, json=confirm)).json()["briefings"] == [paused]
    args = {
        "trigger_id": str(saved.id),
        "revision": 2,
        "plan": {**confirm["plan"], "recurrence": "daily"},
    }
    card = (await client.post(URL, json=command(main_run, "preview", **args))).json()
    changed = await client.post(
        URL, json=command(main_run, "confirm", confirmation_id=card["confirmation_id"], **args)
    )
    (updated,) = changed.json()["briefings"]
    assert updated["revision"] == 3 and updated["active"] and updated["plan"] == args["plan"]
    assert (await db.scalars(select(AgentTrigger.id))).one() == saved.id


async def test_reject_or_revoked_connection_never_start(db, client, main_run, account):
    confirm = await preview(client, main_run, account)
    reject = command(main_run, "reject", confirmation_id=confirm["confirmation_id"])
    assert (await client.post(URL, json=reject)).status_code == 200
    assert (await client.post(URL, json=confirm)).status_code == 409
    next_confirm = await preview(client, main_run, account)
    account.status = "disabled"
    await db.commit()
    assert (await client.post(URL, json=next_confirm)).status_code == 409
    assert not await db.scalar(select(AgentTrigger.id))


async def test_worker_reads_only_one_calendar_once_and_skips_stale_or_paused(
    db, client, main_run, account, monkeypatch
):
    from datetime import timedelta

    from app.agent_runtime.trigger_calendar import capture, firing_scope
    from app.agent_runtime.trigger_execution_claim import claim_trigger_run
    from app.models.agent_trigger_run import AgentTriggerRun
    from app.models.moldy import MoldyOutbox
    from app.services import chat_service

    req = await preview(client, main_run, account)
    res = await client.post(URL, json=req)
    (view,) = res.json()["briefings"]
    trigger = (await db.scalars(select(AgentTrigger))).one()
    tid = trigger.id
    instant = datetime.fromisoformat(view["next_at"])
    clock = capture(instant, trigger.schedule_config)
    assert clock is not None
    monkeypatch.setattr(briefing, "now_utc", lambda: instant)

    async def forbidden(*args, **kwargs):
        pytest.fail("calendar runs cannot load unrelated tools")

    monkeypatch.setattr(chat_service, "prepare_authorized_runtime", forbidden)

    async def fire(payload):
        with firing_scope(payload):
            run = await claim_trigger_run(db, str(tid), tid, force=False, firing_id=uuid4())
        await db.commit()
        return run

    assert await fire({**clock, "revision": 0}) is None
    run = await fire(clock)
    assert isinstance(run, AgentTriggerRun)
    assert run.status == "success" and run.output_preview == "오늘 일정 없음"
    assert run.conversation_id and str(run.conversation_id) != main_run["conversation_id"]
    replay = await fire(clock)
    assert isinstance(replay, AgentTriggerRun) and replay.id == run.id
    assert (await db.scalars(select(MoldyOutbox))).one().source_ref == run.id
    first_id = run.id
    current = (await client.post(URL, json=command(main_run, "list"))).json()["briefings"][0]
    assert current["result_ref"] == str(first_id) and current["summary"] == "오늘 일정 없음"
    next_day = briefing.next_at(briefing.BriefingPlan.model_validate(view["plan"]), instant)
    monkeypatch.setattr(briefing, "now_utc", lambda: next_day + timedelta(minutes=30))
    late = await fire({**clock, "instant": next_day.isoformat()})
    assert isinstance(late, AgentTriggerRun)
    assert late.status == "skipped" and late.reason_code == "late"
    pause = command(main_run, "pause", trigger_id=str(tid), revision=1)
    assert (await client.post(URL, json=pause)).status_code == 200
    assert await fire(clock) is None
    assert len((await db.scalars(select(AgentTriggerRun))).all()) == 2


async def test_read_approval_policy_blocks_before_calendar_call(
    db, client, main_run, account, monkeypatch
):
    from app.guardrails import policy
    from app.guardrails.tool_risk import ToolRiskPolicy

    async def require_approval(*args):
        return ToolRiskPolicy(actions={"read_only": "approval"})

    monkeypatch.setattr(policy, "resolve_tool_risk", require_approval)

    def forbidden(*args):
        pytest.fail("read policy did not run first")

    monkeypatch.setattr(briefing, "calendar_reader", forbidden)
    response = await client.post(
        URL, json=command(main_run, "calendars", credential_id=str(account.id))
    )
    assert response.status_code == 403
    assert not await db.scalar(select(AgentTrigger.id))


def test_scheduler_uses_the_previewed_time_even_in_a_dst_gap():
    from app.services.moldy_calendar import BriefingTimer

    timer = BriefingTimer("America/New_York", "02:30", False)
    now = datetime(2026, 3, 8, 6, tzinfo=UTC)
    first = timer.get_next_fire_time(None, now)
    assert first == datetime(2026, 3, 8, 7, tzinfo=UTC)
    assert timer.get_next_fire_time(first, first) == datetime(2026, 3, 9, 6, 30, tzinfo=UTC)


@pytest.mark.parametrize("change", ["disabled", "deleted", "replaced"])
async def test_credential_change_pauses_until_new_confirmation(
    db, client, main_run, account, monkeypatch, change
):
    from datetime import timedelta
    from unittest.mock import Mock

    from app.agent_runtime.trigger_calendar import capture, firing_scope
    from app.agent_runtime.trigger_execution_claim import claim_trigger_run
    from app.models.agent_trigger_run import AgentTriggerRun

    req = await preview(client, main_run, account)
    view = (await client.post(URL, json=req)).json()["briefings"][0]
    trigger = (await db.scalars(select(AgentTrigger))).one()
    tid = trigger.id
    instant = datetime.fromisoformat(view["next_at"])
    clock = capture(instant, trigger.schedule_config)
    assert clock is not None
    monkeypatch.setattr(briefing, "now_utc", lambda: instant)
    reader = briefing.calendar_reader
    forbidden = Mock(side_effect=AssertionError("no external read"))
    monkeypatch.setattr(briefing, "calendar_reader", forbidden)
    if change == "disabled":
        account.status = "disabled"
    elif change == "deleted":
        await db.delete(account)
    else:
        account.updated_at = account.updated_at + timedelta(minutes=1)
    await db.commit()

    async def fire():
        with firing_scope(clock):
            run = await claim_trigger_run(db, str(tid), tid, force=False, firing_id=uuid4())
        await db.commit()
        return run

    run = await fire()
    assert isinstance(run, AgentTriggerRun)
    assert run.status == "failed" and not run.conversation_id
    reason = "reconfirm" if change == "replaced" else "reconnect"
    assert run.reason_code == reason
    saved = (await client.post(URL, json=command(main_run, "list"))).json()["briefings"][0]
    assert not saved["active"] and not saved["next_at"]
    assert saved["result_ref"] == str(run.id) and saved["reason"] == reason
    assert saved["last_status"] == "failed" and not saved["summary"]
    if change != "deleted":
        account.status = "active"
        await db.commit()
    assert not await fire()
    assert (await db.scalars(select(AgentTriggerRun.id))).one() == run.id
    assert not (await client.post(URL, json=req)).json()["briefings"][0]["active"]
    if change != "deleted":
        monkeypatch.setattr(briefing, "calendar_reader", reader)
        args = {"trigger_id": str(tid), "revision": saved["revision"], "plan": req["plan"]}
        card = (await client.post(URL, json=command(main_run, "preview", **args))).json()
        monkeypatch.setattr(briefing, "calendar_reader", forbidden)
        assert not await fire()
        accepted = await client.post(
            URL, json=command(main_run, "confirm", confirmation_id=card["confirmation_id"], **args)
        )
        new = accepted.json()["briefings"][0]
        assert new["active"] and new["revision"] > saved["revision"]
        assert not await fire()
    forbidden.assert_not_called()


async def test_calendar_revision_checked_again_before_token_resolution(db, account, monkeypatch):
    from unittest.mock import AsyncMock

    from app.credentials import calendar_read
    from app.exceptions import ConflictError

    resolve = AsyncMock()
    monkeypatch.setattr(calendar_read, "resolve_oauth_credential", resolve)
    with pytest.raises(ConflictError, match="캘린더"):
        async with calendar_read.calendar_reader(
            db, unit_context(TEST_USER_ID), account.id, expected_revision="earlier"
        ):
            pytest.fail("stale authority")
    resolve.assert_not_awaited()


async def test_main_delete_pauses_only_its_schedule_and_blocks_late_firing(
    db, client, main_run, account, monkeypatch
):
    from unittest.mock import AsyncMock
    from uuid import UUID

    from app.agent_runtime.trigger_calendar import capture, firing_scope
    from app.agent_runtime.trigger_execution_claim import claim_trigger_run
    from app.models.agent_trigger_run import AgentTriggerRun
    from app.models.conversation import Conversation
    from app.models.moldy import MoldyOutbox
    from tests.test_moldy_sessions import SESSIONS, request

    monkeypatch.setattr("app.agent_runtime.checkpointer.delete_thread", AsyncMock())
    confirm = await preview(client, main_run, account)
    created = await client.post(URL, json=confirm)
    assert created.status_code == 200, created.text
    trigger = (await db.scalars(select(AgentTrigger))).one()
    tid = trigger.id
    instant = datetime.fromisoformat(created.json()["briefings"][0]["next_at"])
    clock = capture(instant, trigger.schedule_config)
    assert clock
    separate = (
        await client.post(
            SESSIONS, json={"request_id": str(uuid4()), "mode": "separate", "intent": "send"}
        )
    ).json()
    other = UUID(separate["conversation_id"])
    assert (await client.get("/api/moldy/home")).status_code == 200
    await db.refresh(trigger)
    assert trigger.status == "active" and await db.get(Conversation, other)
    deleted = await client.delete("/api/conversations/" + main_run["conversation_id"])
    assert deleted.status_code in (200, 204), deleted.text
    await db.refresh(trigger)
    assert trigger.status == "paused" and trigger.next_run_at is None
    assert trigger.schedule_config[briefing.KEY]["revision"] == 2
    denied = await client.post(URL, json=confirm)
    assert denied.status_code in (404, 409)
    opened = await client.post(SESSIONS, json={**request(), "expected_generation": 1})
    assert opened.status_code == 200, opened.text
    assert opened.json()["main_generation"] == 1
    assert opened.json()["conversation_id"] != main_run["conversation_id"]
    assert await db.get(Conversation, other)
    monkeypatch.setattr(briefing, "now_utc", lambda: instant)
    provider = AsyncMock(side_effect=AssertionError("Retired calendar must not be read"))
    monkeypatch.setattr(briefing, "calendar_reader", provider)
    with firing_scope(clock):
        assert await claim_trigger_run(db, str(tid), tid, force=False, firing_id=uuid4()) is None
    provider.assert_not_called()
    assert not await db.scalar(select(AgentTriggerRun.id))
    assert not await db.scalar(select(MoldyOutbox.id))


async def test_branch_roundtrip_retires_decisions_not_confirmed_calendar(
    db, client, main_run, account
):
    from uuid import UUID

    from app.models.agent_trigger_run import AgentTriggerRun
    from app.models.moldy import (
        MoldyContext,
        MoldyDecision,
        MoldyOutbox,
        MoldySearchItem,
        MoldySummary,
    )
    from app.schemas.conversation_scope import ConversationBranchMutation
    from app.services.chat.conversation_mutations import set_active_branch
    from app.services.moldy_sessions import owner

    ctx = unit_context(TEST_USER_ID)
    published = await preview(client, main_run, account)
    accepted = await client.post(URL, json=published)
    assert accepted.status_code == 200, accepted.text
    trigger = (await db.scalars(select(AgentTrigger))).one()
    original_config = trigger.schedule_config.copy()
    proposal = {
        "trigger_id": str(trigger.id),
        "revision": 1,
        "plan": {**published["plan"], "recurrence": "daily"},
    }
    review = await client.post(URL, json=command(main_run, "preview", **proposal))
    assert review.status_code == 200, review.text
    old_card = review.json()["confirmation_id"]
    target = (await db.scalars(select(MoldyContext))).one()
    fields = {**owner(ctx), "context_id": target.id}
    db.add_all(
        [
            MoldyDecision(
                **fields,
                decision_id=uuid4(),
                revision=1,
                topic="목요일",
                source_message_id="message1",
                effective_at=datetime.now(UTC),
                status="current",
            ),
            MoldySummary(
                **fields,
                policy_version="previous",
                from_seq=0,
                through_seq=1,
                source_refs=["message1"],
                payload={"topic": "목요일"},
                status="ready",
                revision=1,
            ),
            MoldySearchItem(
                **fields,
                source_type="message",
                source_id="message1",
                version=1,
                seq=1,
                normalized_text="목요일",
                indexed_at=datetime.now(UTC),
            ),
        ]
    )
    await db.commit()
    for revision, checkpoint in enumerate(("confirmed-sibling", None), start=2):
        await set_active_branch(
            db, ConversationBranchMutation(UUID(main_run["conversation_id"]), ctx, checkpoint)
        )
        await db.commit()
        assert await db.scalar(select(MoldyDecision.status)) == "inactive"
        assert await db.scalar(select(MoldySummary.status)) == "invalid"
        assert not await db.scalar(select(MoldySearchItem.id))
        current = {
            **main_run,
            "main": {**main_run["main"], "context_revision": revision, "checkpoint_id": checkpoint},
        }
        confirmation = command(current, "confirm", confirmation_id=old_card, **proposal)
        denied = await client.post(URL, json=confirmation)
        assert denied.status_code == 409, denied.text
        view = await client.post(URL, json=command(current, "list"))
        assert view.status_code == 200, view.text
        (row,) = view.json()["briefings"]
        assert row["revision"] == 1 and row["active"] and row["plan"] == published["plan"]
        await db.refresh(trigger)
        assert trigger.schedule_config == original_config
        assert not await db.scalar(select(AgentTriggerRun.id))
        assert not await db.scalar(select(MoldyOutbox.id))
