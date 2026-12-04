"""A complete synthetic room work graph, inserted through SQL on the migrated schema."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.database import Base
from app.models import Agent, Conversation, ConversationRun, ConversationRunInput
from app.models.organization import OrganizationMember, TenantMember
from app.models.room import Room, RoomAgent, RoomMemberPeriod
from tests.authz.test_goal_rls_integration import _actor  # noqa: PLC2701

WORK_TABLES = (
    "room_messages",
    "room_requests",
    "room_tasks",
    "room_assignments",
    "room_execution_bindings",
    "room_deliveries",
    "room_assignment_runs",
    "room_question_waits",
    "room_work_commands",
    "room_router_calls",
)


def _insert_runtime(db: Connection, ids: dict[str, UUID]) -> None:
    owner, agent = ids["users"], ids["agents"]
    scope = {"tenant_id": ids["tenants"], "org_id": ids["organizations"], "user_id": owner}
    conversation = ids["conversations"]
    run = ids["conversation_runs"]
    inbox = ids["conversation_run_inputs"]
    db.execute(
        sa.insert(Conversation).values(
            id=conversation,
            **scope,
            agent_id=agent,
            source="room",
            agent_name_snapshot="Agent",
            last_activity_at=datetime.now(UTC),
        )
    )
    db.execute(
        sa.insert(ConversationRun).values(
            id=run,
            **scope,
            agent_id=agent,
            conversation_id=conversation,
            source="chat",
            status="interrupted",
            run_source="CHAT",
            credential_subject_user_id=owner,
            resource_owner_user_id=owner,
            on_behalf_of_user_id=owner,
            interrupt_id="fixture-question",
        )
    )
    db.execute(
        sa.insert(ConversationRunInput).values(
            id=inbox,
            conversation_id=conversation,
            agent_id=agent,
            user_id=owner,
            position=1,
            client_request_id=inbox.hex,
            delivery_key=ids["room_deliveries"].hex,
            source="chat",
            status="claimed",
            run_id=run,
            input_payload={},
        )
    )


BeforeInsert = Callable[[sa.Table, dict[str, Any]], None]


def insert_work_graph(
    db: Connection,
    tenant_id: UUID,
    *,
    same_actor: dict[str, UUID] | None = None,
    same_room: dict[str, UUID] | None = None,
    same_request: dict[str, UUID] | None = None,
    before_insert: BeforeInsert | None = None,
) -> dict[str, UUID]:
    """Seed a room attempt, optionally sharing an actor, room, or request with a prior attempt."""
    assert sum(value is not None for value in (same_actor, same_room, same_request)) <= 1
    room_parent = same_room or same_request
    parent = same_actor or room_parent
    if parent is None:
        _, org, owner, agent = _actor(db, tenant_id)
        db.execute(sa.insert(TenantMember).values(tenant_id=tenant_id, user_id=owner))
        db.execute(
            sa.insert(OrganizationMember).values(tenant_id=tenant_id, org_id=org, user_id=owner)
        )
    else:
        assert tenant_id == parent["tenants"]
        org, owner, agent = (parent[key] for key in ("organizations", "users", "agents"))
    scope = {"tenant_id": tenant_id, "org_id": org}
    if room_parent is not None:
        model = db.scalar(sa.select(Agent.model_id).where(Agent.id == agent))
        agent = uuid4()
        db.execute(
            sa.insert(Agent).values(
                id=agent,
                **scope,
                user_id=owner,
                name="Second agent",
                system_prompt="test",
                model_id=model,
                runtime_name=agent.hex,
            )
        )
    ids = {
        name: uuid4()
        for name in (
            *WORK_TABLES,
            "rooms",
            "room_agents",
            "room_member_periods",
            "conversations",
            "conversation_runs",
            "conversation_run_inputs",
        )
    }
    ids.update(tenants=tenant_id, organizations=org, users=owner, agents=agent)
    if room_parent is not None:
        ids.update(
            rooms=room_parent["rooms"], room_member_periods=room_parent["room_member_periods"]
        )
    if same_request is not None:
        ids.update(
            room_messages=same_request["room_messages"], room_requests=same_request["room_requests"]
        )
    room_scope = {**scope, "room_id": ids["rooms"]}
    if room_parent is None:
        db.execute(sa.insert(Room).values(id=ids["rooms"], user_id=owner, **scope))
        db.execute(
            sa.insert(RoomMemberPeriod).values(
                id=ids["room_member_periods"],
                **room_scope,
                user_id=owner,
                confirmed_sources={"owner": None},
            )
        )
    # The graph also seeds pre-i96 schemas that have no team-lead flag.
    roster = Base.metadata.tables[RoomAgent.__tablename__]
    if db.dialect.name == "postgresql":
        roster = sa.Table(
            RoomAgent.__tablename__, sa.MetaData(), autoload_with=db, resolve_fks=False
        )
    db.execute(
        roster.insert().values(
            id=ids["room_agents"],
            **room_scope,
            agent_id=agent,
            agent_id_snapshot=agent,
            agent_owner_id_snapshot=owner,
            agent_name_snapshot="Agent",
        )
    )
    _insert_runtime(db, ids)
    _insert_work(db, ids, room_scope, new_request=same_request is None, before_insert=before_insert)
    return ids


def _insert_work(
    db: Connection,
    ids: dict[str, UUID],
    scope: dict[str, UUID],
    *,
    new_request: bool,
    before_insert: BeforeInsert | None,
) -> None:
    def write(name: str, **fields: Any) -> None:
        table = Base.metadata.tables[name]
        values = {"id": ids[name], **scope, **fields}
        if before_insert is not None:
            before_insert(table, values)
        db.execute(table.insert(), values)

    owner, agent, roster = ids["users"], ids["agents"], ids["room_agents"]
    message, request, task = ids["room_messages"], ids["room_requests"], ids["room_tasks"]
    period = ids["room_member_periods"]
    if new_request:
        write(
            "room_messages",
            thread_id=message,
            author_user_id=owner,
            member_period_id=period,
            client_request_id=message.hex,
            body="Synthetic task",
            target_agent_ids=[str(agent)],
        )
        write("room_requests", message_id=message, requester_user_id=owner, member_period_id=period)
    write("room_tasks", request_id=request, initial_room_agent_id=roster)
    task_scope = {"request_id": request, "task_id": task}
    conversation, binding = ids["conversations"], ids["room_execution_bindings"]
    write(
        "room_execution_bindings",
        **task_scope,
        room_agent_id=roster,
        agent_id=agent,
        requester_user_id=owner,
        conversation_id=conversation,
        generation=1,
    )
    write(
        "room_assignments",
        **task_scope,
        room_agent_id=roster,
        agent_id=agent,
        attempt_no=1,
        identity_mode="fixed",
        credential_subject_user_id=owner,
        binding_id=binding,
        status="waiting",
        wait_reason="question",
    )
    attempt = {**task_scope, "assignment_id": ids["room_assignments"]}
    accepted = {
        **attempt,
        "binding_id": binding,
        "input_id": ids["conversation_run_inputs"],
        "conversation_id": conversation,
    }
    run = ids["conversation_runs"]
    write("room_deliveries", **accepted, delivery_key=ids["room_deliveries"].hex, status="accepted")
    runs = Base.metadata.tables["room_assignment_runs"]
    sequence = db.execute(
        sa.select(sa.func.coalesce(sa.func.max(runs.c.request_run_number), 0)).where(
            runs.c.request_id == request
        )
    ).scalar_one()
    write("room_assignment_runs", **accepted, run_id=run, request_run_number=sequence + 1)
    write(
        "room_question_waits",
        **attempt,
        conversation_id=conversation,
        run_id=run,
        interrupt_id="fixture-question",
        target_user_id=owner,
        kind="question",
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    write(
        "room_work_commands",
        **task_scope,
        actor_user_id=owner,
        client_request_id=uuid4(),
        expected_assignment_id=ids["room_assignments"],
        operation="reassign",
        status="rejected",
        target_agent_id=agent,
        snapshot={},
    )
    write(
        "room_router_calls",
        request_id=request,
        requester_user_id=owner,
        model_id=db.scalar(sa.select(Agent.model_id).where(Agent.id == agent)),
        model_name="test",
        input_rate=0,
        output_rate=0,
        status="settled",
    )
