"""Exercise direct-ID reads and mutations with a real non-bypass PostgreSQL role."""

from uuid import uuid4

import pytest
import sqlalchemy as sa
from psycopg.errors import InsufficientPrivilege
from sqlalchemy.exc import DBAPIError

from tests.authz.rls_boundary_fixture import CompanyRows, two_companies
from tests.authz.test_rls_inventory_integration import RlsLab, tenant_actor
from tests.authz.test_rls_inventory_integration import rls_lab as rls_lab

pytestmark = pytest.mark.integration
PAYLOAD_TABLES = (
    "tenants",
    "agents",
    "conversations",
    "message_events",
    "message_event_chunks",
    "artifact_versions",
    "agent_api_threads",
    "agent_api_runs",
    "credential_audit_logs",
)


@pytest.fixture(scope="module")
def companies(rls_lab: RlsLab) -> tuple[sa.MetaData, CompanyRows, CompanyRows]:
    with rls_lab.engine.begin() as connection:
        return two_companies(connection)


@pytest.mark.parametrize("name", PAYLOAD_TABLES)
def test_direct_id_read_sees_only_own_company(
    rls_lab: RlsLab, companies: tuple[sa.MetaData, CompanyRows, CompanyRows], name: str
) -> None:
    metadata, own, other = companies
    table = metadata.tables[name]
    with rls_lab.engine.begin() as connection:
        tenant_actor(connection, rls_lab)
        rows = connection.scalars(
            sa.select(table.c.id).where(table.c.id.in_((own.rows[name], other.rows[name])))
        ).all()
        assert rows == [own.rows[name]]


@pytest.mark.parametrize("name", PAYLOAD_TABLES)
def test_direct_id_update_cannot_mutate_other_company(
    rls_lab: RlsLab, companies: tuple[sa.MetaData, CompanyRows, CompanyRows], name: str
) -> None:
    metadata, _, other = companies
    table = metadata.tables[name]
    with rls_lab.engine.begin() as connection:
        tenant_actor(connection, rls_lab)
        result = connection.execute(
            sa.update(table)
            .where(table.c.id == other.rows[name])
            .values(id=other.rows[name])
            .returning(table.c.id)
        ).all()
        assert result == []


@pytest.mark.parametrize("name", PAYLOAD_TABLES)
def test_direct_id_delete_cannot_remove_other_company(
    rls_lab: RlsLab, companies: tuple[sa.MetaData, CompanyRows, CompanyRows], name: str
) -> None:
    metadata, _, other = companies
    table = metadata.tables[name]
    with rls_lab.engine.begin() as connection:
        tenant_actor(connection, rls_lab)
        removed = connection.execute(
            sa.delete(table).where(table.c.id == other.rows[name]).returning(table.c.id)
        ).all()
        assert removed == []


@pytest.mark.parametrize("name", PAYLOAD_TABLES)
def test_direct_insert_rejects_foreign_scope_or_parent(
    rls_lab: RlsLab, companies: tuple[sa.MetaData, CompanyRows, CompanyRows], name: str
) -> None:
    metadata, _, other = companies
    table = metadata.tables[name]
    with rls_lab.engine.begin() as connection:
        prototype = dict(
            connection.execute(sa.select(table).where(table.c.id == other.rows[name]))
            .mappings()
            .one()
        )
        prototype["id"] = uuid4()
        for column in (
            "assistant_msg_id",
            "public_id",
            "runtime_name",
            "slug",
            "secrets_namespace",
        ):
            if column in prototype:
                prototype[column] = uuid4().hex
        if name == "artifact_versions":
            prototype["version_number"] = 2
        tenant_actor(connection, rls_lab)
        with pytest.raises(DBAPIError) as failure, connection.begin_nested():
            connection.execute(sa.insert(table).values(**prototype))
        assert isinstance(failure.value.orig, InsufficientPrivilege)


@pytest.mark.parametrize(
    ("name", "parent"),
    [
        ("message_events", "conversation_id"),
        ("artifact_versions", "artifact_id"),
        ("agent_api_threads", "conversation_id"),
        ("agent_api_runs", "deployment_id"),
        ("agent_api_runs", "thread_id"),
        ("agent_api_runs", "conversation_id"),
        ("credential_audit_logs", "credential_id"),
        ("message_event_chunks", "message_event_id"),
    ],
)
def test_existing_child_cannot_be_reparented_across_companies(
    rls_lab: RlsLab, companies: tuple[sa.MetaData, CompanyRows, CompanyRows], name: str, parent: str
) -> None:
    metadata, own, other = companies
    table = metadata.tables[name]
    with rls_lab.engine.begin() as connection:
        foreign_parent = connection.scalar(
            sa.select(table.c[parent]).where(table.c.id == other.rows[name])
        )
        tenant_actor(connection, rls_lab)
        with pytest.raises(DBAPIError) as failure, connection.begin_nested():
            connection.execute(
                sa.update(table)
                .where(table.c.id == own.rows[name])
                .values({parent: foreign_parent})
            )
        assert isinstance(failure.value.orig, InsufficientPrivilege)


@pytest.mark.parametrize(
    ("name", "column"),
    [
        ("agents", "name"),
        ("message_events", "external_trace_id"),
        ("message_event_chunks", "assistant_msg_id"),
        ("artifact_versions", "object_key"),
        ("agent_api_threads", "external_user"),
        ("agent_api_runs", "error_message"),
        ("credential_audit_logs", "error"),
    ],
)
def test_owned_payload_can_be_updated_with_own_parent(
    rls_lab: RlsLab,
    companies: tuple[sa.MetaData, CompanyRows, CompanyRows],
    name: str,
    column: str,
) -> None:
    metadata, own, _ = companies
    table = metadata.tables[name]
    with rls_lab.engine.begin() as connection:
        tenant_actor(connection, rls_lab)
        updated = connection.scalar(
            sa.update(table)
            .where(table.c.id == own.rows[name])
            .values({column: "modified-by-owner"})
            .returning(table.c[column])
        )
        assert updated == "modified-by-owner"


def test_file_aggregates_follow_company_switch_and_rollback(
    rls_lab: RlsLab, companies: tuple[sa.MetaData, CompanyRows, CompanyRows]
) -> None:
    metadata, own, other = companies
    files = metadata.tables["conversation_artifacts"]
    versions = metadata.tables["artifact_versions"]
    query = (
        sa.select(files.c.tenant_id, sa.func.count(), sa.func.sum(versions.c.size_bytes))
        .select_from(files.join(versions, files.c.id == versions.c.artifact_id))
        .where(
            files.c.id.in_(
                [own.rows["conversation_artifacts"], other.rows["conversation_artifacts"]]
            )
        )
        .group_by(files.c.tenant_id)
    )
    with rls_lab.engine.connect() as connection:
        for company in (own, other, own):
            tenant = company.rows["tenants"]
            tenant_actor(connection, rls_lab, tenant)
            assert connection.execute(query).all() == [(tenant, 1, 1)]
            connection.rollback()
