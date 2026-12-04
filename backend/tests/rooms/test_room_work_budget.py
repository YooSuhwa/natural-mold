"""One durable budget covers the entire request, including failed work and approval resumes."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.feature_settings import (
    PROJECTS_ROOMS,
    ROOM_ALLOW_UNMEASURED_COST,
    ROOM_MAX_ASSIGNMENTS,
    ROOM_MAX_AUTO_RUNS,
    with_feature,
)
from app.models import (
    Agent,
    ConversationRun,
    ConversationRunInput,
    Model,
    Organization,
    Tenant,
    TokenUsage,
)
from app.models.room import Room
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery
from app.services.room_work_budget import (
    RoomBudgetExceeded,
    check_assignment_budget,
    check_dispatch_budget,
    check_room_call_budget,
    freeze_request_budget,
    reserve_room_run_budget,
)
from tests.integration.room_work_graph import insert_work_graph


@pytest.fixture
async def ids(db: AsyncSession) -> dict[str, UUID]:
    tenant_id = uuid4()
    db.add(
        Tenant(
            id=tenant_id,
            slug=tenant_id.hex,
            name="Budget tests",
            secrets_namespace=f"tenants/{tenant_id}",
            settings=with_feature({}, PROJECTS_ROOMS, True),
        )
    )
    await db.flush()
    return await db.run_sync(lambda s: insert_work_graph(s.connection(), tenant_id))


async def test_freeze_and_live_policy_both_bound_further_assignments(
    db: AsyncSession, ids: dict[str, UUID]
) -> None:
    root = await db.get_one(RoomRequest, ids["room_requests"])
    tenant = await db.get_one(Tenant, ids["tenants"])
    tenant.settings = with_feature(tenant.settings, ROOM_MAX_ASSIGNMENTS, "2")
    await db.flush()
    await freeze_request_budget(db, root)
    assert root.max_assignments == 2
    assert root.deadline_at is not None
    await check_assignment_budget(db, root, additional=1)

    tenant.settings = with_feature(tenant.settings, ROOM_MAX_ASSIGNMENTS, "8")
    await db.flush()
    with pytest.raises(RoomBudgetExceeded) as error:
        await check_assignment_budget(db, root, additional=2)
    assert error.value.reason == "assignment_limit"

    tenant.settings = with_feature(tenant.settings, ROOM_MAX_ASSIGNMENTS, "1")
    await db.flush()
    with pytest.raises(RoomBudgetExceeded) as error:
        await check_assignment_budget(db, root, additional=1)
    assert error.value.reason == "assignment_limit"


async def test_approval_wait_releases_shared_slot_and_resume_competes_for_it(
    db: AsyncSession, ids: dict[str, UUID]
) -> None:
    sibling = await db.run_sync(
        lambda s: insert_work_graph(s.connection(), ids["tenants"], same_request=ids)
    )
    root = await db.get_one(RoomRequest, ids["room_requests"])
    original = await db.get_one(RoomAssignment, ids["room_assignments"])
    other = await db.get_one(RoomAssignment, sibling["room_assignments"])
    root.max_concurrent = 1
    original.status, original.wait_reason = "waiting", "approval"
    other.status, other.wait_reason = "running", None
    await db.flush()
    with pytest.raises(RoomBudgetExceeded) as error:
        await check_dispatch_budget(db, root, assignment_id=original.id)
    assert error.value.reason == "concurrent_runs"

    other.status, other.wait_reason = "waiting", "question"
    await db.flush()
    await check_dispatch_budget(db, root, assignment_id=original.id)
    assert original.status == "waiting"
    assert other.status == "waiting"


async def test_expired_request_denies_even_a_previously_admitted_assignment(
    db: AsyncSession, ids: dict[str, UUID]
) -> None:
    root = await db.get_one(RoomRequest, ids["room_requests"])
    deadline = datetime.now(UTC) - timedelta(seconds=1)
    root.deadline_at = deadline
    await db.flush()
    with pytest.raises(RoomBudgetExceeded) as error:
        await check_room_call_budget(db, room_id=root.room_id, request_id=root.id)
    assert error.value.reason == "elapsed"
    with pytest.raises(RoomBudgetExceeded) as error:
        await check_dispatch_budget(db, root, assignment_id=ids["room_assignments"])
    assert error.value.reason == "elapsed"


async def _next_run(
    db: AsyncSession,
    ids: dict[str, UUID],
    *,
    source: str,
    position: int,
    resume: bool = False,
) -> tuple[ConversationRun, UUID]:
    run = ConversationRun(
        conversation_id=ids["conversations"],
        tenant_id=ids["tenants"],
        org_id=ids["organizations"],
        user_id=ids["users"],
        agent_id=ids["agents"],
        status="running",
        is_active=True,
        source="resume" if resume else "chat",
        parent_run_id=ids["conversation_runs"] if resume else None,
        run_source="CHAT",
    )
    db.add(run)
    await db.flush()
    delivery_key = uuid4().hex
    inbox = ConversationRunInput(
        conversation_id=run.conversation_id,
        agent_id=run.agent_id,
        user_id=run.user_id,
        position=position,
        client_request_id=uuid4().hex,
        delivery_key=None if resume else delivery_key,
        source=source,
        status="claimed",
        run_id=run.id,
        input_payload={},
    )
    db.add(inbox)
    await db.flush()
    if resume:
        return run, inbox.id
    db.add(
        RoomDelivery(
            tenant_id=run.tenant_id,
            org_id=run.org_id,
            room_id=ids["rooms"],
            request_id=ids["room_requests"],
            task_id=ids["room_tasks"],
            assignment_id=ids["room_assignments"],
            delivery_key=delivery_key,
            status="accepted",
            binding_id=ids["room_execution_bindings"],
            conversation_id=run.conversation_id,
            input_id=inbox.id,
        )
    )
    await db.flush()
    return run, inbox.id


async def _successor(
    db: AsyncSession, ids: dict[str, UUID], previous: RoomAssignment
) -> RoomAssignment:
    previous.is_current = False
    previous.status, previous.wait_reason = "completed", None
    await db.flush()
    successor = RoomAssignment(
        tenant_id=previous.tenant_id,
        org_id=previous.org_id,
        room_id=previous.room_id,
        request_id=previous.request_id,
        task_id=previous.task_id,
        room_agent_id=previous.room_agent_id,
        agent_id=previous.agent_id,
        attempt_no=previous.attempt_no + 1,
        identity_mode=previous.identity_mode,
        credential_subject_user_id=previous.credential_subject_user_id,
        binding_id=previous.binding_id,
        status="running",
    )
    db.add(successor)
    await db.flush()
    ids["room_assignments"] = successor.id
    return successor


async def test_streak_follows_the_durable_request_and_counts_every_physical_run(
    db: AsyncSession, ids: dict[str, UUID]
) -> None:
    root = await db.get_one(RoomRequest, ids["room_requests"])
    assignment = await db.get_one(RoomAssignment, ids["room_assignments"])
    root.max_auto_streak = 1
    root.max_runs = 4  # initial fixture, first requester delivery, authorized replacement, resume
    root.auto_run_streak = 1
    await db.commit()
    bogus, bogus_input = await _next_run(db, ids, source="room", position=2)
    with pytest.raises(HTTPException) as mismatch:
        await reserve_room_run_budget(db, assignment, bogus, input_id=bogus_input)
    assert mismatch.value.detail == {"code": "ROOM_RUN_INPUT_MISMATCH"}
    await db.rollback()
    root = await db.get_one(RoomRequest, ids["room_requests"])
    assignment = await db.get_one(RoomAssignment, ids["room_assignments"])

    human, human_input = await _next_run(db, ids, source="chat", position=2)
    receipt = await reserve_room_run_budget(db, assignment, human, input_id=human_input)
    assert receipt.turn_kind == "requester" and root.initial_input_consumed
    assert root.auto_run_streak == 0
    human.status, human.is_active = "completed", False
    assignment = await _successor(db, ids, assignment)
    automatic, auto_input = await _next_run(db, ids, source="chat", position=3)
    receipt = await reserve_room_run_budget(db, assignment, automatic, input_id=auto_input)
    assert receipt.turn_kind == "automatic"
    assert await reserve_room_run_budget(db, assignment, automatic, input_id=auto_input) is receipt
    assert root.auto_run_streak == 1
    automatic.status, automatic.is_active = "completed", False
    await db.commit()

    with pytest.raises(RoomBudgetExceeded) as error:
        await check_dispatch_budget(db, root, assignment_id=assignment.id)
    assert error.value.reason == "auto_streak"
    await check_dispatch_budget(db, root, assignment_id=assignment.id, input_source="resume")
    ids["conversation_runs"] = automatic.id
    resume, resume_input = await _next_run(db, ids, source="resume", position=4, resume=True)
    receipt = await reserve_room_run_budget(db, assignment, resume, input_id=resume_input)
    assert receipt.turn_kind == "resume"
    assert root.auto_run_streak == 1
    assert root.run_count == 4
    with pytest.raises(RoomBudgetExceeded) as error:
        await check_dispatch_budget(db, root, assignment_id=assignment.id, input_source="resume")
    assert error.value.reason == "run_limit"


def _usage(ids: dict[str, UUID], cost: str | None, *, router: bool = False) -> TokenUsage:
    return TokenUsage(
        tenant_id=ids["tenants"],
        org_id=ids["organizations"],
        room_id=ids["rooms"],
        room_request_id=ids["room_requests"],
        room_assignment_id=None if router else ids["room_assignments"],
        conversation_id=None if router else ids["conversations"],
        run_id=None if router else ids["conversation_runs"],
        caller_user_id=ids["users"],
        model_name="scripted",
        prompt_tokens=1,
        completion_tokens=1,
        total_tokens=2,
        estimated_cost=Decimal(cost) if cost is not None else None,
    )


async def test_request_spend_includes_another_target_and_preassignment_routing(
    db: AsyncSession, ids: dict[str, UUID]
) -> None:
    sibling = await db.run_sync(
        lambda s: insert_work_graph(s.connection(), ids["tenants"], same_request=ids)
    )
    root = await db.get_one(RoomRequest, ids["room_requests"])
    root.max_cost_usd = Decimal("3")
    db.add_all([_usage(ids, "1.2"), _usage(sibling, "1.3")])
    await db.flush()
    await check_room_call_budget(db, room_id=root.room_id, request_id=root.id)
    db.add(_usage(ids, "0.5", router=True))
    await db.flush()
    with pytest.raises(RoomBudgetExceeded) as error:
        await check_room_call_budget(db, room_id=root.room_id, request_id=root.id)
    assert error.value.reason == "request_spend"


async def test_room_spend_covers_other_requests_but_never_another_room(
    db: AsyncSession, ids: dict[str, UUID]
) -> None:
    same_room = await db.run_sync(
        lambda s: insert_work_graph(s.connection(), ids["tenants"], same_room=ids)
    )
    different_room = await db.run_sync(
        lambda s: insert_work_graph(s.connection(), ids["tenants"], same_actor=ids)
    )
    root = await db.get_one(RoomRequest, ids["room_requests"])
    room = await db.get_one(Room, ids["rooms"])
    room.spend_cap_usd = Decimal("2")
    db.add_all([_usage(different_room, "200"), _usage(ids, "1.25")])
    await db.flush()
    await check_room_call_budget(db, room_id=room.id, request_id=root.id)
    db.add(_usage(same_room, "0.75"))
    await db.flush()
    with pytest.raises(RoomBudgetExceeded) as error:
        await check_room_call_budget(db, room_id=room.id, request_id=root.id)
    assert error.value.reason == "room_spend"


@pytest.mark.parametrize("missing_posting", [False, True])
async def test_strict_budget_holds_unpriced_or_unreported_usage(
    db: AsyncSession, ids: dict[str, UUID], missing_posting: bool
) -> None:
    root = await db.get_one(RoomRequest, ids["room_requests"])
    tenant = await db.get_one(Tenant, ids["tenants"])
    if not missing_posting:
        db.add(_usage(ids, None))
    await db.flush()
    await check_room_call_budget(db, room_id=root.room_id, request_id=root.id)
    tenant.settings = with_feature(tenant.settings, ROOM_ALLOW_UNMEASURED_COST, False)
    await db.flush()
    with pytest.raises(RoomBudgetExceeded) as error:
        await check_room_call_budget(db, room_id=root.room_id, request_id=root.id)
    assert error.value.reason == "unmeasured_spend"


async def test_strict_pre_model_check_accepts_only_a_guaranteed_price(
    db: AsyncSession, ids: dict[str, UUID]
) -> None:
    root = await db.get_one(RoomRequest, ids["room_requests"])
    tenant = await db.get_one(Tenant, ids["tenants"])
    tenant.settings = with_feature(tenant.settings, ROOM_ALLOW_UNMEASURED_COST, False)
    agent = await db.get_one(Agent, ids["agents"])
    assert agent.model_id is not None
    model = await db.get_one(Model, agent.model_id)
    db.add(_usage(ids, "0.02"))
    model.cost_per_input_token = Decimal("0.000010")
    model.cost_per_output_token = Decimal("0.000020")
    await db.flush()

    with pytest.raises(RoomBudgetExceeded) as error:
        await check_room_call_budget(
            db, room_id=root.room_id, request_id=root.id, before_model=True, model_id=model.id
        )
    assert error.value.reason == "unquoted_model"
    model.cost_per_input_token = model.cost_per_output_token = Decimal(0)
    await db.flush()
    await check_room_call_budget(
        db, room_id=root.room_id, request_id=root.id, before_model=True, model_id=model.id
    )


async def test_installed_auto_spend_cap_includes_auxiliary_charges(
    db: AsyncSession, ids: dict[str, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "inbox_auto_run_cost_limit", 0.75)
    root = await db.get_one(RoomRequest, ids["room_requests"])
    root.auto_run_streak = root.run_count = 1
    first = await db.get_one(RoomAssignmentRun, ids["room_assignment_runs"])
    first.turn_kind = "automatic"
    assignment = await db.get_one(RoomAssignment, ids["room_assignments"])
    assignment = await _successor(db, ids, assignment)
    main = _usage(ids, "0.50")
    auxiliary = _usage(ids, "0.25")
    auxiliary.run_id = None
    auxiliary.auxiliary_run_id = ids["conversation_runs"]
    db.add(main)
    await db.flush()
    await check_dispatch_budget(db, root, assignment_id=assignment.id)
    db.add(auxiliary)
    await db.flush()
    with pytest.raises(RoomBudgetExceeded) as error:
        await check_dispatch_budget(db, root, assignment_id=assignment.id)
    assert error.value.reason == "auto_spend"
    await check_dispatch_budget(db, root, assignment_id=assignment.id, input_source="resume")
    assert root.auto_run_streak == 1


async def test_pruned_run_receipt_never_refunds_consumed_physical_capacity(
    db: AsyncSession, ids: dict[str, UUID]
) -> None:
    root = await db.get_one(RoomRequest, ids["room_requests"])
    assignment = await db.get_one(RoomAssignment, ids["room_assignments"])
    assignment.status, assignment.wait_reason = "running", None
    root.max_runs = 2
    admitted, admitted_input = await _next_run(db, ids, source="chat", position=2)
    receipt = await reserve_room_run_budget(db, assignment, admitted, input_id=admitted_input)
    assert receipt.request_run_number == 2
    admitted.status, admitted.is_active = "completed", False
    await db.delete(receipt)
    await db.commit()

    extra, extra_input = await _next_run(db, ids, source="chat", position=3)
    with pytest.raises(RoomBudgetExceeded) as error:
        await reserve_room_run_budget(db, assignment, extra, input_id=extra_input)
    assert error.value.reason == "run_limit"
    await db.rollback()
    root = await db.get_one(RoomRequest, ids["room_requests"])
    assert root.run_count == 2
    assert await db.scalar(select(func.count()).select_from(RoomAssignmentRun)) == 1


@pytest.mark.parametrize("input_rate", [None, Decimal("0.000001")])
async def test_strict_tariff_checked_at_dispatch_and_again_before_run_attachment(
    db: AsyncSession, ids: dict[str, UUID], input_rate: Decimal | None
) -> None:
    root = await db.get_one(RoomRequest, ids["room_requests"])
    assignment = await db.get_one(RoomAssignment, ids["room_assignments"])
    tenant = await db.get_one(Tenant, ids["tenants"])
    tenant.settings = with_feature(tenant.settings, ROOM_ALLOW_UNMEASURED_COST, False)
    agent = await db.get_one(Agent, ids["agents"])
    assert agent.model_id is not None
    model = await db.get_one(Model, agent.model_id)
    db.add(_usage(ids, "0.02"))
    model.cost_per_input_token = input_rate
    model.cost_per_output_token = Decimal(0)
    await db.flush()

    with pytest.raises(RoomBudgetExceeded) as hold:
        await check_dispatch_budget(db, root, assignment_id=assignment.id, input_source="chat")
    assert hold.value.reason == "unquoted_model"
    prior_count = root.run_count
    model.cost_per_input_token = Decimal(0)
    await db.flush()
    await check_dispatch_budget(db, root, assignment_id=assignment.id, input_source="chat")
    assignment.status, assignment.wait_reason = "running", None
    model.cost_per_input_token = input_rate
    await db.commit()

    attempt, input_id = await _next_run(db, ids, source="chat", position=2)
    with pytest.raises(RoomBudgetExceeded) as changed_price:
        await reserve_room_run_budget(db, assignment, attempt, input_id=input_id)
    assert changed_price.value.reason == "unquoted_model"
    await db.rollback()
    root = await db.get_one(RoomRequest, ids["room_requests"])
    assignment = await db.get_one(RoomAssignment, ids["room_assignments"])
    assert root.run_count == prior_count
    assert await db.scalar(select(func.count()).select_from(RoomAssignmentRun)) == 1
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 1

    model.cost_per_input_token = Decimal(0)
    await db.flush()
    free_run, free_input = await _next_run(db, ids, source="chat", position=2)
    receipt = await reserve_room_run_budget(db, assignment, free_run, input_id=free_input)
    assert receipt.run_id == free_run.id
    assert receipt.request_run_number == 2


async def test_auto_spend_cannot_replace_purged_streak_turn_with_a_pre_requester_turn(
    db: AsyncSession, ids: dict[str, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "inbox_auto_run_cost_limit", 1.0)
    root = await db.get_one(RoomRequest, ids["room_requests"])
    assignment = await db.get_one(RoomAssignment, ids["room_assignments"])
    assignment.status, assignment.wait_reason = "running", None
    previous = await db.get_one(RoomAssignmentRun, ids["room_assignment_runs"])
    previous.turn_kind = "automatic"
    root.run_count = root.auto_run_streak = 1

    human, human_input = await _next_run(db, ids, source="chat", position=2)
    await reserve_room_run_budget(db, assignment, human, input_id=human_input)
    human.status, human.is_active = "completed", False
    await db.flush()
    assignment = await _successor(db, ids, assignment)
    auto, auto_input = await _next_run(db, ids, source="chat", position=3)
    current = await reserve_room_run_budget(db, assignment, auto, input_id=auto_input)
    auto.status, auto.is_active = "completed", False
    await db.flush()
    assert root.run_count == 3
    assert root.auto_run_streak == 1
    await check_dispatch_budget(db, root, assignment_id=assignment.id)
    await db.delete(current)
    await db.flush()
    with pytest.raises(RoomBudgetExceeded) as hold:
        await check_dispatch_budget(db, root, assignment_id=assignment.id)
    assert hold.value.reason == "auto_spend"


async def test_linked_room_uses_the_lower_deployment_and_configured_automatic_turn_cap(
    db: AsyncSession, ids: dict[str, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "inbox_auto_run_limit", 1)
    root = await db.get_one(RoomRequest, ids["room_requests"])
    tenant = await db.get_one(Tenant, ids["tenants"])
    org = await db.get_one(Organization, ids["organizations"])
    tenant.settings = with_feature(tenant.settings, ROOM_MAX_AUTO_RUNS, "10")
    org.settings = with_feature(org.settings, ROOM_MAX_AUTO_RUNS, "10")
    assignment = await db.get_one(RoomAssignment, ids["room_assignments"])
    assignment.status, assignment.wait_reason = "running", None
    await db.flush()
    await freeze_request_budget(db, root)
    assert root.max_auto_streak == 1
    assignment = await _successor(db, ids, assignment)
    run, input_id = await _next_run(db, ids, source="chat", position=2)
    await reserve_room_run_budget(db, assignment, run, input_id=input_id)
    run.status, run.is_active = "completed", False
    await db.flush()
    with pytest.raises(RoomBudgetExceeded) as blocked:
        await check_dispatch_budget(db, root, assignment_id=assignment.id)
    assert blocked.value.reason == "auto_streak"
    assert root.auto_run_streak == 1
