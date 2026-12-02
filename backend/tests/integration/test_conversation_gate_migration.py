"""An i67 pending command survives the gate migration and remains private to its company."""

from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from alembic import command
from app.conversation_gate.policy import GatePolicy
from app.models.conversation import Conversation
from app.services.ag_ui_request_digest import receipt_digests
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import rls_lab
from tests.authz.test_ag_ui_command_receipt_integration import Actor, actor

_TARGET = "i68_conversation_gate"


def _write_command(
    db: Connection,
    inputs: sa.Table,
    receipts: sa.Table,
    owner: Actor,
    *,
    checked: bool,
) -> UUID:
    queued_id = uuid4()
    public_id = "checked-command" if checked else "legacy-command"
    agent_id = db.scalar(
        sa.select(Conversation.agent_id).where(Conversation.id == owner.conversation)
    )
    provenance = {}
    digest_columns = {"request_digest": "b" * 64}
    if checked:
        policy = GatePolicy(
            owner.context.tenant_id,
            mode="enforce",
            configured_mode="enforce",
            prohibit_original=True,
        )
        provenance = {
            "admission_policy_version": policy.version,
            "admission_inspection_status": "complete",
            "admission_detector_version": policy.detector_version,
            "admission_policy_snapshot": policy.to_snapshot(),
        }
        version, digest = receipt_digests(
            owner.context.tenant_id, digest_columns["request_digest"], prohibit_original=True
        ).select(None)
        digest_columns = {"request_digest": digest, "request_digest_version": version}
    db.execute(
        inputs.insert().values(
            id=queued_id,
            conversation_id=owner.conversation,
            agent_id=agent_id,
            user_id=owner.context.user_id,
            client_request_id=public_id,
            source="chat",
            status="pending",
            priority=0,
            position=2 if checked else 1,
            revision=1,
            input_payload={"messages": [{"role": "user", "content": "example"}]},
            attachment_ids=[],
            created_at=sa.func.now(),
            updated_at=sa.func.now(),
            **provenance,
        )
    )
    db.execute(
        receipts.insert().values(
            conversation_id=owner.conversation,
            public_run_id=public_id,
            input_id=queued_id,
            tenant_id=owner.context.tenant_id,
            org_id=owner.context.org_id,
            user_id=owner.context.user_id,
            **digest_columns,
            created_at=sa.func.now(),
        )
    )
    return queued_id


def _tables(db: Connection) -> tuple[sa.Table, sa.Table]:
    meta = sa.MetaData()
    inputs = sa.Table("conversation_run_inputs", meta, autoload_with=db, resolve_fks=False)
    receipts = sa.Table("ag_ui_command_receipts", meta, autoload_with=db, resolve_fks=False)
    return inputs, receipts


def test_upgrade_preserves_legacy_command_and_isolates_admission_fields() -> None:
    with rls_lab() as lab:
        config = alembic_config(lab.admin_url)
        command.downgrade(config, "i67_workflow_edit_conversation")
        owners = [actor(lab, tenant) for tenant in (lab.tenant_a, lab.tenant_b)]
        with lab.admin.begin() as db:
            old_inputs, old_receipts = _tables(db)
            assert "admission_policy_version" not in old_inputs.c
            assert "request_digest_version" not in old_receipts.c
            legacy_ids = [
                _write_command(db, old_inputs, old_receipts, owner, checked=False)
                for owner in owners
            ]
            old_queries = [
                sa.select(table).where(table.c.conversation_id == owner.conversation)
                for owner in owners
                for table in (old_inputs, old_receipts)
            ]
            before = [db.execute(query).mappings().one() for query in old_queries]

        command.upgrade(config, _TARGET)
        with lab.admin.connect() as db:
            # Execute exactly the projections of the previous binary on the upgraded schema.
            assert [db.execute(query).mappings().one() for query in old_queries] == before
            inputs, receipts = _tables(db)

        app = sa.create_engine(lab.app_url)
        try:
            for i, owner in enumerate(owners):
                with app.begin() as db:
                    assert db.scalar(
                        sa.text(
                            "SELECT current_user = :role AND NOT rolsuper AND NOT rolbypassrls "
                            "FROM pg_roles WHERE rolname = current_user"
                        ),
                        {"role": lab.role},
                    )
                    db.execute(
                        sa.text("SELECT set_config('app.tenant_id', :tenant, true)"),
                        {"tenant": str(owner.context.tenant_id)},
                    )
                    assert db.execute(
                        sa.select(
                            inputs.c.id,
                            inputs.c.admission_policy_version,
                            inputs.c.admission_inspection_status,
                            inputs.c.admission_detector_version,
                            inputs.c.admission_policy_snapshot,
                        )
                    ).all() == [(legacy_ids[i], None, None, None, None)]
                    assert db.execute(
                        sa.select(receipts.c.input_id, receipts.c.request_digest_version)
                    ).all() == [(legacy_ids[i], "sha256-v1")]
                    for table in (inputs, receipts):
                        update = (
                            table.update()
                            .where(table.c.conversation_id == owners[1 - i].conversation)
                            .values(conversation_id=table.c.conversation_id)
                        )
                        assert db.execute(update).rowcount == 0
                    checked_id = _write_command(db, inputs, receipts, owner, checked=True)
                    stored = (
                        db.execute(sa.select(inputs).where(inputs.c.id == checked_id))
                        .mappings()
                        .one()
                    )
                    assert stored["admission_inspection_status"] == "complete"
                    assert (
                        stored["admission_policy_snapshot"]["version"]
                        == stored["admission_policy_version"]
                    )
                    assert (
                        stored["admission_policy_snapshot"]["detector_version"]
                        == stored["admission_detector_version"]
                    )
                    receipt_version = db.scalar(
                        sa.select(receipts.c.request_digest_version).where(
                            receipts.c.input_id == checked_id
                        )
                    )
                    assert isinstance(receipt_version, str) and receipt_version.startswith(
                        "tenant-hmac-v1:"
                    )
                    with pytest.raises(IntegrityError) as mismatch, db.begin_nested():
                        db.execute(
                            inputs.update()
                            .where(inputs.c.id == checked_id)
                            .values(admission_detector_version="different-detector")
                        )
                    assert (
                        getattr(getattr(mismatch.value.orig, "diag", None), "constraint_name", None)
                        == "ck_run_inputs_admission_pin"
                    )
        finally:
            app.dispose()

        with pytest.raises(RuntimeError, match="Conversation admission pins or versioned receipts"):
            command.downgrade(config, "i67_workflow_edit_conversation")
        with lab.admin.connect() as db:
            assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == _TARGET
