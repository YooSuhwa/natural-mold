"""Room migration compatibility and tenant isolation with a non-owner PostgreSQL role."""

from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError, ProgrammingError

from alembic import command
from app.authz.org_context import OrgContext
from app.config import settings
from app.models import Agent, User
from app.models.authz import ResourceGrant
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.authz.test_goal_rls_integration import _actor  # noqa: PLC2701

BEFORE = "i69_tenant_role_audit_scope"
TARGET = "i70_rooms"
ROOM_TABLES = (
    "rooms",
    "room_agents",
    "room_instruction_versions",
    "room_file_versions",
    "room_member_periods",
)


@dataclass(frozen=True)
class Actor:
    context: OrgContext
    agent_id: UUID


def _seed_actor(lab: RlsLab, tenant: UUID) -> Actor:
    with lab.admin.begin() as db:
        tenant, org, user, agent = _actor(db, tenant)
    return Actor(OrgContext(org, tenant, user), agent)


def _tables(db: Connection) -> dict[str, sa.Table]:
    meta = sa.MetaData()
    return {name: sa.Table(name, meta, autoload_with=db, resolve_fks=False) for name in ROOM_TABLES}


def _insert_rows(db: Connection, tables: dict[str, sa.Table], person: Actor) -> dict[str, UUID]:
    context = person.context
    scope = {"tenant_id": context.tenant_id, "org_id": context.org_id}
    ids = {name: uuid4() for name in ROOM_TABLES}
    db.execute(tables["rooms"].insert().values(id=ids["rooms"], user_id=context.user_id, **scope))
    child = {**scope, "room_id": ids["rooms"]}
    db.execute(
        tables["room_agents"]
        .insert()
        .values(
            id=ids["room_agents"],
            agent_id=person.agent_id,
            agent_id_snapshot=person.agent_id,
            agent_name_snapshot=db.scalar(sa.select(Agent.name).where(Agent.id == person.agent_id)),
            agent_owner_id_snapshot=context.user_id,
            **child,
        )
    )
    db.execute(
        tables["room_instruction_versions"]
        .insert()
        .values(id=ids["room_instruction_versions"], version=1, body="fixture", **child)
    )
    db.execute(
        tables["room_file_versions"]
        .insert()
        .values(
            id=ids["room_file_versions"],
            file_id=uuid4(),
            version=1,
            name="fixture.txt",
            storage_key=f"room/{ids['rooms']}/1",
            media_type="text/plain",
            byte_size=0,
            **child,
        )
    )
    db.execute(
        tables["room_member_periods"]
        .insert()
        .values(id=ids["room_member_periods"], user_id=context.user_id, **child)
    )
    return ids


def _grant(person: Actor, room: UUID) -> sa.Insert:
    return sa.insert(ResourceGrant).values(
        id=uuid4(),
        tenant_id=person.context.tenant_id,
        org_id=person.context.org_id,
        resource_type="room",
        resource_id=room,
        relation="member",
        principal_type="user",
        principal_id=person.context.user_id,
        grant_kind="share",
    )


def _reject(
    db: Connection, statement: sa.Executable, sqlstate: str, *, constraint: str | None = None
) -> None:
    with pytest.raises(IntegrityError) as error, db.begin_nested():
        db.execute(statement)
    assert getattr(error.value.orig, "sqlstate", None) == sqlstate
    if constraint is not None:
        assert (
            getattr(getattr(error.value.orig, "diag", None), "constraint_name", None) == constraint
        )


def _assert_pre_room_checks(db: Connection, owner: Actor) -> None:
    for kind, relation in (("room", "viewer"), ("agent", "member")):
        _reject(db, _grant(owner, uuid4()).values(resource_type=kind, relation=relation), "23514")


def _check_owner_deletion(db: Connection, rooms: sa.Table, owner: Actor) -> None:
    user_id, room_id = uuid4(), uuid4()
    db.execute(sa.insert(User).values(id=user_id, name="Owner", email=f"{user_id.hex}@users.test"))
    db.execute(
        rooms.insert().values(
            id=room_id,
            user_id=user_id,
            org_id=owner.context.org_id,
            tenant_id=owner.context.tenant_id,
        )
    )
    room = rooms.c.id == room_id
    remove_user = sa.delete(User).where(User.id == user_id)
    for archived_at in (None, sa.func.now()):
        db.execute(rooms.update().where(room).values(archived_at=archived_at))
        _reject(db, remove_user, "23514")
    db.execute(rooms.update().where(room).values(deleted_at=sa.func.now()))
    db.execute(remove_user)
    assert db.execute(sa.select(rooms.c.user_id).where(room)).scalar_one() is None
    db.execute(rooms.delete().where(room))


def test_i70_preserves_existing_conversations_and_refuses_lossy_downgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with rls_lab() as lab:
        cfg = alembic_config(lab.admin_url)
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        command.downgrade(cfg, BEFORE)
        owner = _seed_actor(lab, lab.tenant_a)
        with lab.admin.begin() as db:
            historic = sa.Table("conversations", sa.MetaData(), autoload_with=db, resolve_fks=False)
            conversation = uuid4()
            db.execute(
                historic.insert().values(
                    id=conversation,
                    org_id=owner.context.org_id,
                    tenant_id=lab.tenant_a,
                    user_id=owner.context.user_id,
                    agent_id=owner.agent_id,
                    agent_name_snapshot="Agent",
                    source="ui",
                    is_pinned=False,
                    message_timestamps={},
                    unread_count=0,
                    last_activity_source="user",
                    created_at=sa.func.now(),
                    updated_at=sa.func.now(),
                    last_activity_at=sa.func.now(),
                )
            )
            events = sa.Table("message_events", sa.MetaData(), autoload_with=db, resolve_fks=False)
            message_id = uuid4().hex
            transcript = [
                {"id": f"{message_id}-1", "event": "message_delta", "data": {"text": "hi"}}
            ]
            db.execute(
                events.insert().values(
                    id=uuid4(),
                    conversation_id=conversation,
                    assistant_msg_id=message_id,
                    created_at=sa.func.now(),
                    events=transcript,
                    last_event_id=transcript[0]["id"],
                )
            )
            query = (
                sa.select(historic, events.c.events, events.c.last_event_id)
                .join(events, events.c.conversation_id == historic.c.id)
                .where(historic.c.id == conversation)
            )
            before = db.execute(query).mappings().one()
            assert before["source"] == "ui"
            assert before["events"] == transcript
            _assert_pre_room_checks(db, owner)
            legacy_grant = db.scalar(
                _grant(owner, before["agent_id"])
                .values(resource_type="agent", relation="viewer")
                .returning(ResourceGrant.id)
            )

        command.upgrade(cfg, TARGET)
        with lab.admin.begin() as db:
            assert db.execute(query).mappings().one() == before
            tables = _tables(db)
            _check_owner_deletion(db, tables["rooms"], owner)
            rows = _insert_rows(db, tables, owner)
            room_grant = _grant(owner, rows["rooms"])
            for invalid in (
                {"relation": "viewer"},
                {"principal_type": "tenant"},
                {"resource_type": "agent"},
            ):
                _reject(db, room_grant.values(**invalid), "23514")

        with pytest.raises(RuntimeError, match="i70_rooms"):
            command.downgrade(cfg, BEFORE)
        with lab.admin.begin() as db:
            assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == TARGET
            for name, row_id in rows.items():
                assert db.scalar(sa.select(tables[name].c.id)) == row_id
            db.execute(_grant(owner, rows["rooms"]))
            for table in reversed(tables.values()):
                db.execute(table.delete())

        # A retained grant is also part of the authorization history.
        with pytest.raises(RuntimeError, match="i70_rooms"):
            command.downgrade(cfg, BEFORE)
        with lab.admin.begin() as db:
            db.execute(sa.delete(ResourceGrant).where(ResourceGrant.resource_id == rows["rooms"]))
        command.downgrade(cfg, BEFORE)
        with lab.admin.begin() as db:
            assert not set(ROOM_TABLES).intersection(sa.inspect(db).get_table_names())
            assert db.execute(query).mappings().one() == before
            assert (
                db.scalar(sa.select(ResourceGrant.relation).where(ResourceGrant.id == legacy_grant))
                == "viewer"
            )
            _assert_pre_room_checks(db, owner)
        command.upgrade(cfg, TARGET)
        with lab.admin.connect() as db:
            assert db.execute(query).mappings().one() == before
            assert set(_tables(db)) == set(ROOM_TABLES)


def _check_application_role(db: Connection, lab: RlsLab) -> None:
    assert (
        db.scalar(
            sa.text(
                "SELECT current_user = :role AND NOT rolsuper AND NOT rolbypassrls "
                "FROM pg_roles WHERE rolname = current_user"
            ),
            {"role": lab.role},
        )
        is True
    )
    flags = db.execute(
        sa.text(
            "SELECT c.relname, c.relrowsecurity AND c.relforcerowsecurity "
            "AND NOT pg_has_role(c.relowner, 'MEMBER') "
            "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='public' AND c.relname = ANY(:tables)"
        ),
        {"tables": list(ROOM_TABLES)},
    )
    assert dict(flags.tuples().all()) == dict.fromkeys(ROOM_TABLES, True)


def test_room_children_and_membership_periods_share_the_room_scope() -> None:
    with rls_lab() as lab:
        owners = [_seed_actor(lab, tenant) for tenant in (lab.tenant_a, lab.tenant_b)]
        other_actor = _seed_actor(lab, lab.tenant_a)
        other_org = other_actor.context
        with lab.admin.begin() as db:
            tables = _tables(db)
            rows = [_insert_rows(db, tables, owner) for owner in owners]
            foreign_rooms = [uuid4(), uuid4()]
            rooms = tables["rooms"]
            db.execute(
                rooms.insert(),
                [
                    {
                        "id": rid,
                        "org_id": ctx.org_id,
                        "tenant_id": ctx.tenant_id,
                        "user_id": ctx.user_id,
                    }
                    for rid, ctx in zip(foreign_rooms, (other_org, owners[1].context), strict=True)
                ],
            )
            for name in ROOM_TABLES[1:]:
                table = tables[name]
                for wrong_room in foreign_rooms:
                    move = (
                        table.update().where(table.c.id == rows[0][name]).values(room_id=wrong_room)
                    )
                    if name == "room_instruction_versions":
                        # Published instruction identity cannot be moved, even to an allowed room.
                        _reject(db, move, "23514", constraint="ck_room_instruction_immutable")
                        invalid = table.insert().values(
                            id=uuid4(),
                            version=1,
                            body="fixture",
                            room_id=wrong_room,
                            org_id=owners[0].context.org_id,
                            tenant_id=owners[0].context.tenant_id,
                        )
                        _reject(db, invalid, "23503")
                    else:
                        _reject(db, move, "23503")
            agents = tables["room_agents"]
            db.execute(sa.text("SET CONSTRAINTS fk_room_agents_agent_scope IMMEDIATE"))
            for wrong_agent in (owners[1].agent_id, other_actor.agent_id):
                _reject(
                    db,
                    agents.update()
                    .where(agents.c.id == rows[0][agents.name])
                    .values(agent_id=wrong_agent, agent_id_snapshot=wrong_agent),
                    "23503",
                )
            db.execute(sa.text("SET CONSTRAINTS fk_room_agents_agent_scope DEFERRED"))
            db.execute(rooms.delete().where(rooms.c.id.in_(foreign_rooms)))
            owner = owners[0].context
            db.execute(sa.delete(Agent).where(Agent.id == owners[0].agent_id))
            retained = db.execute(
                sa.select(
                    agents.c.agent_id,
                    agents.c.agent_id_snapshot,
                    agents.c.agent_name_snapshot,
                    agents.c.agent_owner_id_snapshot,
                ).where(agents.c.id == rows[0][agents.name])
            ).one()
            assert retained == (None, owners[0].agent_id, "Agent", owner.user_id)
            periods = tables["room_member_periods"]
            open_interval = periods.insert().values(
                id=uuid4(),
                tenant_id=owner.tenant_id,
                org_id=owner.org_id,
                room_id=rows[0]["rooms"],
                user_id=owner.user_id,
            )
            _reject(db, open_interval, "23505")
            db.execute(
                periods.update()
                .where(periods.c.id == rows[0][periods.name])
                .values(ended_at=sa.func.now())
            )
            rows[0][periods.name] = db.execute(open_interval.returning(periods.c.id)).scalar_one()

        app = sa.create_engine(lab.app_url)
        try:
            with app.begin() as db:
                _check_application_role(db, lab)
                for table in tables.values():
                    assert db.scalar(sa.select(sa.func.count()).select_from(table)) == 0
            for i, owner_row in enumerate(owners):
                with app.begin() as db:
                    db.execute(
                        sa.text("SELECT set_config('app.tenant_id', :tenant, true)"),
                        {"tenant": str(owner_row.context.tenant_id)},
                    )
                    for name, table in tables.items():
                        visible = sa.select(table.c.id)
                        if name == periods.name:
                            visible = visible.where(table.c.ended_at.is_(None))
                        assert db.scalars(visible).all() == [rows[i][name]]
                        assert (
                            db.execute(
                                table.update()
                                .where(table.c.id == rows[1 - i][name])
                                .values(id=table.c.id)
                            ).rowcount
                            == 0
                        )
                    foreign = owners[1 - i].context
                    with pytest.raises(ProgrammingError) as error, db.begin_nested():
                        db.execute(
                            tables["rooms"]
                            .insert()
                            .values(
                                id=uuid4(),
                                user_id=foreign.user_id,
                                tenant_id=foreign.tenant_id,
                                org_id=foreign.org_id,
                            )
                        )
                    assert getattr(error.value.orig, "sqlstate", None) == "42501"
        finally:
            app.dispose()
