"""Running totals start from what the older records say, and a rollback keeps those records."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Connection

from alembic import command
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, rls_lab

BEFORE, TARGET = "c448_mcp_call_timeout", "l01_llm_gateway"
MONTH = datetime(2026, 12, 1, tzinfo=UTC)
WEEK = datetime(2026, 12, 21, tzinfo=UTC)
NOW = datetime(2026, 12, 26, tzinfo=UTC)


@pytest.fixture
def lab() -> Iterator[RlsLab]:
    with rls_lab(revision=BEFORE) as ready:
        yield ready


def _insert(db: Connection, table: str, **values: object) -> None:
    db.execute(sa.table(table, *(sa.column(name) for name in values)).insert().values(**values))


def _seed(db: Connection, tenant: UUID) -> dict[str, UUID]:
    org, user, agent = uuid4(), uuid4(), uuid4()
    now = {"created_at": NOW, "updated_at": NOW}
    db.execute(
        sa.text(
            "INSERT INTO organizations (id,tenant_id,name,slug,status,settings,created_at,"
            "updated_at) VALUES (:id,:tenant,'o',:slug,'active','{}',now(),now())"
        ),
        {"id": org, "tenant": tenant, "slug": org.hex},
    )
    db.execute(sa.text("SET session_replication_role = replica"))
    _insert(
        db,
        "mcp_servers",
        id=uuid4(),
        user_id=user,
        org_id=org,
        tenant_id=tenant,
        name="Timeout fixture",
        transport="streamable_http",
        url="https://example.test/mcp",
        status="connected",
        call_timeout_seconds=145,
        **now,
    )
    days = ((date(2026, 11, 30), "100"), (date(2026, 12, 3), "2"), (date(2026, 12, 22), "0.5"))
    for day, cost in days:
        for table, target, subject in (
            ("daily_spend_user", "user_id", user),
            ("daily_spend_agent", "agent_id", agent),
        ):
            extra = {"org_id": org, "tenant_id": tenant}
            columns = {
                column["name"] for column in sa.inspect(db).get_columns(table)
            } & extra.keys()
            _insert(
                db,
                table,
                id=uuid4(),
                date=day,
                total_tokens_in=1,
                total_tokens_out=1,
                total_cost_usd=Decimal(cost),
                request_count=1,
                **{target: subject},
                **{name: extra[name] for name in columns},
            )
    for amount, direction in (("3", 1), ("1", -1)):
        _insert(
            db,
            "execution_company_charges",
            tenant_id=tenant,
            event_id=uuid4(),
            amount_usd=Decimal(amount),
            occurred_on=date(2026, 12, 10),
            source_kind="tavily",
            direction=direction,
            **now,
        )
    periods = {
        "tenant": (str(tenant), "month", MONTH, 31),
        "org": (str(org), "month", MONTH, 31),
        "user_month": (f"{org}/{user}", "month", MONTH, 31),
        "user_week": (f"{org}/{user}", "week", WEEK, 7),
        "agent": (str(agent), "month", MONTH, 31),
    }
    ids = {name: uuid4() for name in periods}
    for name, (subject, kind, start, length) in periods.items():
        _insert(
            db,
            "execution_budget_periods",
            tenant_id=tenant,
            period_id=ids[name],
            axis=name.split("_")[0],
            subject_key=subject,
            period_kind=kind,
            period_start=start,
            period_end=start + timedelta(days=length),
            currency="USD",
            **now,
        )
    for state, amount, released in (
        ("reserved", "0.7", "0"),
        ("unknown", "0.2", "0.05"),
        ("settled", "9", "1"),
        ("released", "5", "5"),
    ):
        scope = {"tenant_id": tenant, "org_id": org, "scope_kind": "org", "scope_id": org}
        hold = uuid4()
        _insert(
            db,
            "execution_reservations",
            reservation_id=hold,
            effect_id=uuid4(),
            billing_kind="member",
            provider="tavily",
            currency="USD",
            rate_version="v1",
            max_amount=Decimal(amount),
            state=state,
            **scope,
            **now,
        )
        for name in ("tenant", "agent"):
            _insert(
                db,
                "execution_reservation_scopes",
                reservation_id=hold,
                period_id=ids[name],
                allocated=Decimal(amount),
                released=Decimal(released),
                **scope,
                **now,
            )
    db.execute(sa.text("SET session_replication_role = origin"))
    return ids


EXPECTED = {
    "tenant": ("0.85", "4.5"),
    "org": ("0", "2.5"),
    "user_month": ("0", "2.5"),
    "user_week": ("0", "0.5"),
    "agent": ("0.85", "2.5"),
}


def _totals(db: Connection, ids: dict[str, UUID]) -> dict[str, tuple[Decimal, Decimal]]:
    rows = db.execute(sa.text("SELECT period_id, held, posted FROM execution_budget_periods"))
    found = {row[0]: (row[1], row[2]) for row in rows}
    return {name: found[period] for name, period in ids.items() if period in found}


def _wanted() -> dict[str, tuple[Decimal, Decimal]]:
    return {name: (Decimal(held), Decimal(posted)) for name, (held, posted) in EXPECTED.items()}


def _columns(db: Connection) -> set[str]:
    return {
        f"{table}.{column['name']}"
        for table in sa.inspect(db).get_table_names()
        for column in sa.inspect(db).get_columns(table)
    }


def _assert_timeout_preserved(db: Connection, tenant: UUID) -> None:
    timeout = db.execute(
        sa.text(
            "SELECT call_timeout_seconds FROM mcp_servers WHERE tenant_id=:tenant AND name=:name"
        ),
        {"tenant": tenant, "name": "Timeout fixture"},
    ).scalar_one()
    assert timeout == 145


def test_up_down_and_up_again(lab: RlsLab) -> None:
    config = alembic_config(lab.admin_url)
    with lab.admin.begin() as db:
        before = _columns(db)
        ids = _seed(db, lab.tenant_a)
        other = _seed(db, lab.tenant_b)

    command.upgrade(config, "head")
    with lab.admin.connect() as db:
        _assert_timeout_preserved(db, lab.tenant_a)
        assert _totals(db, ids) == _totals(db, other) == _wanted()

    command.downgrade(config, BEFORE)
    with lab.admin.connect() as db:
        _assert_timeout_preserved(db, lab.tenant_a)
        assert _columns(db) == before
        count = db.scalar(sa.text("SELECT count(*) FROM execution_reservations"))
        assert count == 8

    command.upgrade(config, "head")
    with lab.admin.begin() as db:
        _assert_timeout_preserved(db, lab.tenant_a)
        assert _totals(db, ids) == _wanted()
        db.execute(sa.text("UPDATE execution_budget_periods SET held = 7, posted = 7"))

    engine = sa.create_engine(lab.app_url)
    try:
        with engine.begin() as db:
            db.execute(sa.text("SET LOCAL app.scope = 'platform'"))
            db.execute(sa.text("SET LOCAL app.execution_accounting = 'on'"))
            for statement in _backfill():
                db.execute(sa.text(statement))
    finally:
        engine.dispose()
    with lab.admin.connect() as db:
        _assert_timeout_preserved(db, lab.tenant_a)
        assert _totals(db, ids) == _totals(db, other) == _wanted()


def test_a_rollback_stops_while_calls_without_a_person_exist(lab: RlsLab) -> None:
    config = alembic_config(lab.admin_url)
    command.upgrade(config, "head")
    with lab.admin.begin() as db:
        tenant = lab.tenant_a
        _insert(
            db,
            "execution_requests",
            request_id=uuid4(),
            tenant_id=tenant,
            scope_kind="tenant",
            scope_id=tenant,
            source_kind="memory_index",
            source_id="job",
            target_id=tenant,
            revision=1,
            accept_key="a" * 64,
            input_digest="b" * 64,
            digest_key_version="v1",
            config_digest="c" * 64,
            deadline=NOW,
            timezone="UTC",
            state="succeeded",
        )
    with pytest.raises(RuntimeError, match="without a person"):
        command.downgrade(config, BEFORE)


def _backfill() -> tuple[str, ...]:
    script = ScriptDirectory.from_config(alembic_config(sa.make_url("postgresql://unused/unused")))
    return script.get_revision(TARGET).module.BACKFILL
