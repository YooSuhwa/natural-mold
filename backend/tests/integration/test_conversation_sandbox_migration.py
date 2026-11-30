"""i62 on PostgreSQL: workspaces without a goal, and an unresolved one beside a live one."""

from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from alembic import command
from app.models.goal_sandbox import GoalSandbox
from app.models.organization import Organization, Tenant
from tests.authz.i06_rls_lab import BACKEND, async_url, rls_lab

pytestmark = pytest.mark.integration


def _config(admin_url: sa.URL) -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    cfg.attributes["database_url"] = async_url(admin_url)
    return cfg


def _row(tenant: object, org: object, scope_hash: str, **values: object) -> dict[str, object]:
    now = datetime.now(UTC).replace(tzinfo=None)
    return {
        "id": uuid4(),
        "tenant_id": tenant,
        "org_id": org,
        "user_id": uuid4(),
        "conversation_id": uuid4(),
        "goal_id": None,
        "goal_version": None,
        "agent_id": uuid4(),
        "policy_version": 1,
        "policy_hash": "1" * 64,
        "image": "sha256:1",
        "skill_id": uuid4(),
        "skill_hash": "2" * 64,
        "skill_set": {},
        "scope_hash": scope_hash,
        "state": "ready",
        "receipt": {},
        "last_used_at": now,
        "updated_at": now,
        **values,
    }


def test_conversation_workspaces_migrate_and_refuse_a_lossy_downgrade() -> None:
    with rls_lab() as lab:
        cfg = _config(lab.admin_url)
        tenant, org = uuid4(), uuid4()
        with lab.admin.begin() as db:
            db.execute(
                sa.insert(Tenant).values(
                    id=tenant, name="T", slug=tenant.hex, secrets_namespace=tenant.hex
                )
            )
            db.execute(
                sa.insert(Organization).values(id=org, tenant_id=tenant, name="O", slug=org.hex)
            )
            table = cast("sa.Table", GoalSandbox.__table__)
            # A goal needs both its id and its version.
            with pytest.raises(IntegrityError), db.begin_nested():
                db.execute(sa.insert(table).values(_row(tenant, org, "a" * 64, goal_id=uuid4())))
            # An unresolved workspace no longer holds its scope's live slot.
            db.execute(sa.insert(table).values(_row(tenant, org, "b" * 64, state="unresolved")))
            db.execute(sa.insert(table).values(_row(tenant, org, "b" * 64)))
            with pytest.raises(IntegrityError), db.begin_nested():
                db.execute(sa.insert(table).values(_row(tenant, org, "b" * 64)))

        with pytest.raises(RuntimeError, match="no goal"):
            command.downgrade(cfg, "i61_steer_attachments")
        with lab.admin.begin() as db:
            db.execute(
                sa.update(table)
                .where(table.c.state == "ready")
                .values(goal_id=uuid4(), goal_version=1)
            )
            db.execute(
                sa.update(table)
                .where(table.c.state == "unresolved")
                .values(goal_id=uuid4(), goal_version=1)
            )
        with pytest.raises(RuntimeError, match="shares a live scope"):
            command.downgrade(cfg, "i61_steer_attachments")
        with lab.admin.begin() as db:
            db.execute(sa.delete(table).where(table.c.state == "unresolved"))
        command.downgrade(cfg, "i61_steer_attachments")
        with lab.admin.connect() as db:
            columns = {c["name"]: c for c in sa.inspect(db).get_columns("goal_sandboxes")}
            assert not columns["goal_id"]["nullable"] and not columns["goal_version"]["nullable"]
        command.upgrade(cfg, "head")
