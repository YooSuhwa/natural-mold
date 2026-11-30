"""Background work and the notice that work has ended are separate choices.

"Hand ten searches to subagents, give me the results in this conversation, and send
nothing to my notification inbox" has to work: with the notices off new tasks are still
accepted and their results still reach the conversation that started them.
"""

from __future__ import annotations

import importlib.util
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.async_tasks import service
from app.async_tasks.service import TaskRefused
from app.config import Settings, settings
from app.feature_settings import (
    AGENTS_ASYNC_SUBAGENTS,
    ASYNC_MAX_CONCURRENT,
    ASYNC_MAX_MINUTES,
    ASYNC_MAX_OPEN,
    ASYNC_PARENT_AUTO_RUNS,
    ASYNC_USER_STARTED,
    CHAT_GOALS,
    CHAT_PAST_CONVERSATIONS,
    CHAT_STEER,
    CHAT_WORK_NOTIFICATIONS,
    CONVERSATION_MESSAGES,
    REGISTRY,
    Setting,
    Stored,
    allowed_above,
    check_storable,
    decide,
    work_notices_permitted,
)
from app.models.chat_notification_outbox import ChatNotificationOutbox
from app.models.notification import Notification
from app.models.organization import Organization, Tenant
from app.services.chat_notification_outbox import drain_chat_notification_outbox
from app.services.feature_settings_admin import _limits, _rows
from app.services.independent_job_notifications import project_job_terminal
from app.services.independent_jobs import jobs_allowed
from tests.test_async_task_parent_approvals import _ask, _decide
from tests.test_async_task_parent_approvals import resumes as resumes
from tests.test_async_task_turns import _finish, _many, _working
from tests.test_async_tasks import OWNER, Parent, _inbox, _run, _start
from tests.test_async_tasks import background_work_on as background_work_on
from tests.test_async_tasks import parent as parent
from tests.test_independent_chat_jobs import JobRequest
from tests.test_independent_chat_jobs import job_request as job_request
from tests.test_independent_chat_jobs import launch as launch

TASKS, NOTICES = AGENTS_ASYNC_SUBAGENTS, CHAT_WORK_NOTIFICATIONS


def _company_default(monkeypatch: pytest.MonkeyPatch, key: str, value: bool) -> None:
    """What a company without a stored value gets, as its administrator's switch would."""
    monkeypatch.setitem(
        cast("dict[str, Setting]", REGISTRY),
        key,
        replace(REGISTRY[key], defaults={"personal": True, "company": value}),
    )


async def _notices(db: AsyncSession) -> list[ChatNotificationOutbox]:
    rows = await db.scalars(
        select(ChatNotificationOutbox).execution_options(populate_existing=True)
    )
    return list(rows)


async def _end_as_worker(db: AsyncSession, run_id: uuid.UUID, status: str = "completed") -> None:
    """The worker's terminal step: the turn, the parent's result, then the user's notice."""
    await _finish(db, run_id, status)
    await project_job_terminal(db, await _run(db, run_id))
    await db.commit()


# --- the settings themselves -------------------------------------------------------------


def test_the_installation_offers_the_features_unless_it_is_told_to_stop() -> None:
    fields = Settings.model_fields
    for flag in (
        "independent_chat_jobs_enabled",
        "chat_work_notifications_enabled",
        "inbox_agent_sources_enabled",
    ):
        assert fields[flag].default is True, flag
    # Not part of this switch-over.
    assert fields["child_tasks_enabled"].default is False


@pytest.mark.parametrize(
    ("tasks", "notices"), [(True, True), (True, False), (False, True), (False, False)]
)
def test_a_company_chooses_background_work_and_its_notices_apart(
    tasks: bool, notices: bool
) -> None:
    stored = Stored(kind="company", company={TASKS: tasks, NOTICES: notices})

    assert decide(TASKS, stored).value is tasks
    assert decide(NOTICES, stored).value is notices
    assert decide(ASYNC_USER_STARTED, stored).value is tasks
    # Either can be switched whatever the other says.
    for key in (TASKS, NOTICES):
        assert allowed_above(REGISTRY[key], "company", stored)
        assert check_storable(key, "company", True, stored) is True


def test_only_real_dependencies_are_registered() -> None:
    needs = {key: setting.requires for key, setting in REGISTRY.items() if setting.requires}
    assert needs == {
        ASYNC_USER_STARTED: (TASKS,),
        # F04 instructions to a running child live under the same company switch (C1).
        "agents.async_subagents.child_instructions": (TASKS,),
        "chat.conversation_messages.receive": (CONVERSATION_MESSAGES,),
    }


@pytest.mark.parametrize(
    ("stop", "tasks", "allowed"), [(True, True, True), (True, False, False), (False, True, False)]
)
def test_child_instructions_follow_the_company_switch_and_the_emergency_stop(
    monkeypatch: pytest.MonkeyPatch, stop: bool, tasks: bool, allowed: bool
) -> None:
    from app.config import settings
    from app.feature_settings import ASYNC_CHILD_INSTRUCTIONS

    monkeypatch.setattr(settings, "child_tasks_enabled", stop)
    stored = Stored(kind="company", company={TASKS: tasks})
    assert decide(ASYNC_CHILD_INSTRUCTIONS, stored).value is allowed
    # A personal tenant has background work on by default, so only the stop decides.
    assert decide(ASYNC_CHILD_INSTRUCTIONS, Stored(kind="personal")).value is stop
    independent = (CHAT_STEER, CHAT_GOALS, CHAT_PAST_CONVERSATIONS, NOTICES, TASKS)
    assert all(not REGISTRY[key].requires for key in independent)


@pytest.mark.parametrize(
    ("flag", "stopped", "kept"),
    [
        ("independent_chat_jobs_enabled", TASKS, NOTICES),
        ("chat_work_notifications_enabled", NOTICES, TASKS),
    ],
)
def test_an_installation_stop_reaches_its_own_feature_only(
    monkeypatch: pytest.MonkeyPatch, flag: str, stopped: str, kept: str
) -> None:
    stored = Stored(kind="company", company={TASKS: True, NOTICES: True})
    monkeypatch.setattr(settings, flag, False)

    state = decide(stopped, stored)
    assert (state.value, state.blocked_by, state.reason) == (False, "operator", "operator_stop")
    assert decide(kept, stored).value is True
    assert not allowed_above(REGISTRY[stopped], "company", stored)
    # What the company stored is untouched: the feature is back when the stop is lifted.
    monkeypatch.setattr(settings, flag, True)
    assert decide(stopped, stored).value is True


def test_a_stored_choice_survives_the_layer_above_going_off_and_on() -> None:
    organization = {TASKS: True, ASYNC_USER_STARTED: False, ASYNC_MAX_CONCURRENT: "2"}
    on = Stored(kind="company", company={TASKS: True}, organization=organization)
    off = replace(on, company={TASKS: False})

    blocked = decide(TASKS, off)
    assert (blocked.value, blocked.blocked_by, blocked.reason) == (False, "company", "company_off")
    assert not allowed_above(REGISTRY[TASKS], "organization", off)
    # The organization's own rows are read from what it stored, not from what applies.
    [row] = [row for row in _rows("organization", off) if row.key == TASKS]
    assert (row.stored, row.own, row.allowed_above) == (True, True, False)
    again = replace(off, company={TASKS: True})
    assert decide(TASKS, again).value is True
    assert decide(ASYNC_USER_STARTED, again).value is False
    assert decide(ASYNC_MAX_CONCURRENT, again).value == "2"


def test_a_layer_that_has_a_feature_off_can_still_turn_it_on_itself() -> None:
    stored = Stored(kind="company", company={TASKS: True}, organization={TASKS: False})

    [row] = [row for row in _rows("organization", stored) if row.key == TASKS]
    assert (row.value, row.blocked_by, row.reason) == (False, "organization", "organization_off")
    assert row.allowed_above is True
    assert check_storable(TASKS, "organization", True, stored) is True
    # What depends on it says so, and names the layer that can change it.
    [needs] = [row for row in _rows("organization", stored) if row.key == ASYNC_USER_STARTED]
    assert (needs.allowed_above, needs.blocked_by, needs.reason) == (
        False,
        "organization",
        f"requires:{TASKS}",
    )


def test_a_limit_names_the_feature_it_belongs_to_and_whether_it_is_in_use() -> None:
    off = Stored(kind="company", company={TASKS: False}, organization={ASYNC_MAX_OPEN: "10"})
    expected = {
        ASYNC_MAX_CONCURRENT: (TASKS,),
        ASYNC_MAX_OPEN: (TASKS,),
        ASYNC_MAX_MINUTES: (TASKS,),
        ASYNC_PARENT_AUTO_RUNS: (TASKS, CONVERSATION_MESSAGES),
    }
    rows = {row.key: row for row in _limits("organization", off) if row.key in expected}
    assert {key: row.applies_to for key, row in rows.items()} == expected
    assert all(not row.active for row in rows.values())
    waiting = rows[ASYNC_MAX_OPEN]
    # Kept as stored; only not in use, because the company has the feature off.
    assert (waiting.stored, waiting.value) == ("10", "10")
    assert (waiting.blocked_by, waiting.reason) == ("company", f"requires:{TASKS}")

    on = replace(off, company={TASKS: True})
    enabled = [row for row in _limits("organization", on) if row.key in expected]
    assert all(row.active and row.reason is None for row in enabled)
    # The runs a result may start also follow requests between conversations.
    messages_only = Stored(kind="company", company={TASKS: False, CONVERSATION_MESSAGES: True})
    in_use = {
        row.key: row.active for row in _limits("company", messages_only) if row.key in expected
    }
    assert in_use == {
        ASYNC_MAX_CONCURRENT: False,
        ASYNC_MAX_OPEN: False,
        ASYNC_MAX_MINUTES: False,
        ASYNC_PARENT_AUTO_RUNS: True,
    }


# --- accepting work ----------------------------------------------------------------------


async def test_tasks_are_accepted_and_reported_to_the_parent_with_the_notices_off(
    db: AsyncSession,
    parent: Parent,
    monkeypatch: pytest.MonkeyPatch,
    resumes: list[tuple[uuid.UUID, list[str]]],
) -> None:
    _company_default(monkeypatch, NOTICES, False)
    assert await jobs_allowed(db, OWNER, user_started=False)
    assert not await work_notices_permitted(db, OWNER)

    jobs = await _many(db, parent, 10)
    assert len(await _working(db, parent)) == 3
    # One of them stops for a mail the user has to allow; the others go on without it.
    mail, *others = jobs
    row = await _ask(db, mail, monkeypatch)
    for job in others:
        await _end_as_worker(db, job.child_run_id)
        assert len(await _working(db, parent)) <= 3
    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    assert len(inputs) + len(steers) == 9

    await _decide(db, row, "approve")
    [(resumed, _kinds)] = resumes
    await _end_as_worker(db, resumed)

    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    given = sorted((entry.sender_task_id for entry in [*inputs, *steers]), key=str)
    assert given == sorted((job.id for job in jobs), key=str)
    # Ten results in the conversation, nothing for the notification inbox.
    assert await _notices(db) == []
    assert (
        list(await db.scalars(select(Notification.id).where(Notification.kind.like("chat_%"))))
        == []
    )


async def test_a_cancelled_and_a_timed_out_task_still_settle_with_the_notices_off(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime

    from app.async_tasks import results

    _company_default(monkeypatch, NOTICES, False)
    cancelled, overdue, done = await _many(db, parent, 3)

    await service.cancel_task(db, parent.scope, cancelled.id)
    await db.commit()
    await _end_as_worker(db, cancelled.child_run_id, "canceled")
    overdue.timed_out_at = datetime.now(UTC)
    await db.commit()
    await _end_as_worker(db, overdue.child_run_id, "canceled")
    await results.deliver_job_result(overdue.id, OWNER)
    await _end_as_worker(db, done.child_run_id)

    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    by_task = {entry.sender_task_id: entry.text for entry in [*inputs, *steers]}
    assert set(by_task) == {overdue.id, done.id}  # a cancelled task reports nothing
    assert "<status>timeout</status>" in by_task[overdue.id]
    assert await _notices(db) == []


async def test_work_notices_are_sent_without_background_work_being_allowed(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = await _start(db, parent)
    _company_default(monkeypatch, TASKS, False)

    with pytest.raises(TaskRefused):
        async with db.begin_nested():
            await _start(db, parent, call="after-switch-off")
    assert not await jobs_allowed(db, OWNER, user_started=False)
    # The notices are someone else's choice: work that ends still announces itself.
    assert await work_notices_permitted(db, OWNER)
    await _end_as_worker(db, job.child_run_id)
    assert [row.source_id for row in await _notices(db)] == [job.id]


async def test_both_off_refuses_new_work_and_sends_nothing(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = await _start(db, parent)
    _company_default(monkeypatch, TASKS, False)
    _company_default(monkeypatch, NOTICES, False)

    with pytest.raises(TaskRefused):
        async with db.begin_nested():
            await _start(db, parent, call="after-switch-off")
    await _end_as_worker(db, job.child_run_id)

    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    assert [entry.sender_task_id for entry in [*inputs, *steers]] == [job.id]
    assert await _notices(db) == []


async def test_a_notice_waiting_to_be_sent_is_dropped_when_the_notices_go_off(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = await _many(db, parent, 2)
    await _end_as_worker(db, first.child_run_id)
    [pending] = await _notices(db)
    assert pending.status == "pending"

    # Switched off after the task was accepted and its notice queued.
    _company_default(monkeypatch, NOTICES, False)
    await _end_as_worker(db, second.child_run_id)
    assert await drain_chat_notification_outbox(db, tenant_id=OWNER.tenant_id) == 1
    await db.commit()

    [dropped] = await _notices(db)
    assert (dropped.source_id, dropped.status, dropped.notification_id) == (
        first.id,
        "suppressed",
        None,
    )
    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    assert len(inputs) + len(steers) == 2


async def test_giving_the_parent_a_result_is_not_a_notice_to_the_user(
    db: AsyncSession, parent: Parent
) -> None:
    from app.async_tasks import results

    job = await _start(db, parent)
    await _finish(db, job.child_run_id)  # the turn and the parent's result, no notice step
    await results.deliver_job_result(job.id, OWNER)

    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    assert len(inputs) + len(steers) == 1
    assert await _notices(db) == []
    assert list(await db.scalars(select(Notification.id))) == []


async def test_the_installations_notice_stop_leaves_the_work_alone(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "chat_work_notifications_enabled", False)

    jobs = await _many(db, parent, 4)
    for job in jobs:
        await _end_as_worker(db, job.child_run_id)

    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    assert len(inputs) + len(steers) == 4
    # Also for work accepted while the stop was on: nothing new is queued for anyone.
    assert await _notices(db) == []


async def test_the_installations_work_stop_refuses_new_tasks_and_keeps_the_notices(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = await _start(db, parent)
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", False)

    with pytest.raises(TaskRefused):
        async with db.begin_nested():
            await _start(db, parent, call="while-stopped")
    await _end_as_worker(db, job.child_run_id)

    assert [row.source_id for row in await _notices(db)] == [job.id]
    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    assert len(inputs) + len(steers) == 1


async def test_the_agent_is_offered_its_subagents_with_the_notices_off(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent_runtime.runtime_policy import RuntimePolicyV1
    from app.models.conversation import Conversation
    from app.services.conversation_agent_context import async_subagent_targets

    _company_default(monkeypatch, NOTICES, False)
    conversation = await db.get(Conversation, parent.scope.conversation_id)
    assert conversation is not None
    policy = RuntimePolicyV1.model_validate(
        {"version": 1, "async_subagents": {"agents": {parent.target.agent_id: {}}}}
    )
    linked = [
        {"name": "child", "description": "Compares vendors.", "agent_id": parent.target.agent_id}
    ]

    async def offered() -> tuple[Any, ...]:
        return await async_subagent_targets(db, conversation, OWNER, policy, linked)

    assert await offered() == await _with_notices_on(monkeypatch, offered)
    _company_default(monkeypatch, TASKS, False)
    assert await offered() == ()


async def _with_notices_on(monkeypatch: pytest.MonkeyPatch, read: Any) -> Any:
    with monkeypatch.context() as on:
        _company_default(on, NOTICES, True)
        return await read()


async def test_a_user_starts_work_from_the_chat_screen_with_the_notices_off(
    db: AsyncSession,
    client: AsyncClient,
    job_request: JobRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _company_default(monkeypatch, NOTICES, False)

    listing = await client.get(job_request.listing, params={"run_id": str(job_request.run_id)})
    assert listing.json()["enabled"] is True
    created = await client.post(job_request.create_path, json=job_request.payload())
    assert created.status_code == 201, created.text

    # The user's own start has its own switch, which still follows background work.
    _company_default(monkeypatch, ASYNC_USER_STARTED, False)
    refused = await client.post(
        job_request.create_path, json={**job_request.payload(), "request_id": str(uuid.uuid4())}
    )
    assert refused.status_code == 409
    assert await jobs_allowed(db, OWNER, user_started=False)


async def test_an_organizations_change_applies_from_the_next_request(
    db: AsyncSession, parent: Parent
) -> None:
    organization = await db.get(Organization, OWNER.org_id)
    tenant = await db.get(Tenant, OWNER.tenant_id)
    assert organization is not None and tenant is not None
    tenant.settings = {**(tenant.settings or {}), "features": {TASKS: True, NOTICES: False}}
    await db.commit()
    first = await _start(db, parent)

    organization.settings = {**(organization.settings or {}), "features": {TASKS: False}}
    await db.commit()
    with pytest.raises(TaskRefused):
        async with db.begin_nested():
            await _start(db, parent, call="organization-off")
    await db.commit()

    # Following the company again is clearing the organization's own value.
    organization.settings = {**(organization.settings or {}), "features": {}}
    await db.commit()
    assert (await _start(db, parent, call="organization-follows")).id != first.id


# --- i59: which existing companies keep the work ------------------------------------------


def _i59() -> Any:
    path = Path(__file__).parents[1] / "alembic/versions/i59_async_subagent_tasks.py"
    spec = importlib.util.spec_from_file_location("i59_async_subagent_tasks", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("jobs", "notices", "scope"),
    [
        (True, True, "all"),  # an installation that used the work names both on
        (None, None, "used"),  # nothing named: today's default says nothing about the past
        (True, None, "used"),
        (None, True, "used"),
        (False, True, "none"),  # a named stop
        (True, False, "none"),
        (False, None, "none"),
        (None, False, "none"),
        (False, False, "none"),
    ],
)
def test_i59_records_existing_companies_only_where_the_work_was_on_before(
    jobs: bool | None, notices: bool | None, scope: str
) -> None:
    assert _i59()._backfill_scope(jobs, notices) == scope


def test_i59_reads_a_switch_as_named_only_when_the_environment_names_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _i59()
    named = set(settings.model_fields_set) - {"independent_chat_jobs_enabled"}
    monkeypatch.setattr(settings, "__pydantic_fields_set__", named)
    assert module._named("independent_chat_jobs_enabled") is None

    monkeypatch.setattr(
        settings, "__pydantic_fields_set__", named | {"independent_chat_jobs_enabled"}
    )
    assert module._named("independent_chat_jobs_enabled") is settings.independent_chat_jobs_enabled


@pytest.mark.parametrize("only_used", [False, True])
async def test_i59_keeps_what_a_company_stored_and_adds_only_what_is_missing(
    db: AsyncSession, parent: Parent, only_used: bool
) -> None:
    await _start(db, parent)  # the test company has such work stored
    used = await db.get(Tenant, OWNER.tenant_id)
    assert used is not None
    used.settings = {"unrelated": 4, "features": {NOTICES: False}}
    unused, personal = (
        Tenant(id=uuid.uuid4(), name=name, slug=uuid.uuid4().hex, secrets_namespace=name)
        for name in ("unused", "personal")
    )
    unused.settings = {"features": {"other": True}}
    personal.settings = {"kind": "personal"}
    db.add_all([unused, personal])
    await db.commit()
    ids = (used.id, unused.id, personal.id)

    connection = await db.connection()
    await connection.run_sync(lambda sync: _i59()._record_allowed(sync, only_used=only_used))
    await db.commit()

    rows = await db.execute(
        select(Tenant.id, Tenant.settings)
        .where(Tenant.id.in_(ids))
        .execution_options(populate_existing=True)
    )
    stored = dict(rows.tuples().all())
    # A stored "off" stays off; only the missing key is added.
    assert stored[used.id] == {"unrelated": 4, "features": {NOTICES: False, TASKS: True}}
    assert stored[personal.id] == {"kind": "personal"}
    assert stored[unused.id] == (
        {"features": {"other": True}}
        if only_used
        else {"features": {"other": True, NOTICES: True, TASKS: True}}
    )
    assert sa.inspect(used).persistent


@pytest.mark.parametrize(
    ("delivery", "completed", "stuck"),
    [("all", True, True), ("needs_me", False, True), ("off", False, False)],
)
async def test_the_user_picks_which_work_notices_reach_the_inbox(
    db: AsyncSession, parent: Parent, delivery: str, completed: bool, stuck: bool
) -> None:
    """C1 setting 3: a report of an end, a request that needs the user, or no notice at all."""
    from app.feature_settings import WORK_NOTICE_DELIVERY
    from app.models.user import User

    user = await db.get(User, OWNER.user_id)
    assert user is not None
    user.preferences = {**(user.preferences or {}), WORK_NOTICE_DELIVERY: delivery}
    await db.commit()

    assert await work_notices_permitted(db, OWNER) is (delivery != "off")
    assert await work_notices_permitted(db, OWNER, "chat_task.completed") is completed
    assert await work_notices_permitted(db, OWNER, "chat_goal.completed") is completed
    assert await work_notices_permitted(db, OWNER, "chat_goal.blocked") is stuck
    assert await work_notices_permitted(db, OWNER, "chat_goal.approval_requested") is stuck

    job = await _start(db, parent)
    await _end_as_worker(db, job.child_run_id)
    assert [row.source_id for row in await _notices(db)] == ([job.id] if completed else [])


async def test_a_queued_notice_follows_the_choice_the_user_made_after_it_was_queued(
    db: AsyncSession, parent: Parent
) -> None:
    from app.feature_settings import WORK_NOTICE_DELIVERY
    from app.models.user import User
    from app.services.chat_notification_outbox import drain_chat_notification_outbox

    job = await _start(db, parent)
    await _end_as_worker(db, job.child_run_id)
    [queued] = await _notices(db)
    user = await db.get(User, OWNER.user_id)
    assert user is not None
    user.preferences = {**(user.preferences or {}), WORK_NOTICE_DELIVERY: "needs_me"}
    await db.commit()

    await drain_chat_notification_outbox(db, tenant_id=OWNER.tenant_id, outbox_id=queued.id)
    await db.commit()
    [after] = await _notices(db)
    assert after.status == "suppressed" and after.notification_id is None
