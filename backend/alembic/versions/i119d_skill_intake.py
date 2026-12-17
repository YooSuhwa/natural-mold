"""Scoped skill evidence following S0-1."""

from sqlalchemy import text

from alembic import op
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i119d_skill_intake"
down_revision = "i118_execution_contract"
branch_labels = None
depends_on = None
TABLES = (
    "skill_intakes",
    "skill_inspections",
    "skill_installations",
    "platform_skill_inspections",
    "skill_catalog_verdicts",
)


def upgrade() -> None:
    op.execute("""
CREATE TABLE skill_intakes (
    key VARCHAR(64) NOT NULL,
    body_digest VARCHAR(64) NOT NULL,
    source VARCHAR(30) NOT NULL,
    source_ref JSON NOT NULL,
    target_id UUID,
    revision_id UUID,
    content_hash VARCHAR(64) NOT NULL,
    profile_digest VARCHAR(64) NOT NULL,
    job_id UUID,
    generation INTEGER NOT NULL,
    inspection_id UUID,
    state VARCHAR(30) NOT NULL,
    approved_digest VARCHAR(64),
    approval_id UUID,
    result JSON,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    tenant_id UUID NOT NULL,
    org_id UUID NOT NULL,
    user_id UUID NOT NULL,
    id UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_skill_intakes_org_id_organizations FOREIGN KEY(org_id, tenant_id) REFERENCES
organizations (id, tenant_id) ON DELETE CASCADE,
    CONSTRAINT uq_intake_key UNIQUE (tenant_id, org_id, user_id, key),
    CONSTRAINT uq_intake_scope UNIQUE (id, tenant_id, org_id, user_id),
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)

""")
    op.execute("""
CREATE TABLE skill_inspections (
    intake_id UUID NOT NULL,
    generation INTEGER NOT NULL,
    attempt INTEGER NOT NULL,
    content_hash VARCHAR(64) NOT NULL,
    profile_digest VARCHAR(64) NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    report_digest VARCHAR(64) NOT NULL,
    report JSON NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    tenant_id UUID NOT NULL,
    org_id UUID NOT NULL,
    user_id UUID NOT NULL,
    id UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_skill_inspections_org_id_organizations FOREIGN KEY(org_id, tenant_id)
REFERENCES organizations (id, tenant_id) ON DELETE CASCADE,
    FOREIGN KEY(intake_id, tenant_id, org_id, user_id) REFERENCES skill_intakes (id, tenant_id,
org_id, user_id) ON DELETE CASCADE,
    CONSTRAINT uq_inspection_attempt UNIQUE (intake_id, generation, attempt),
    CONSTRAINT uq_inspection_scope UNIQUE (id, intake_id, tenant_id, org_id, user_id),
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)

""")
    op.execute("""
CREATE TABLE skill_installations (
    skill_id UUID NOT NULL,
    revision_id UUID NOT NULL,
    intake_id UUID NOT NULL,
    inspection_id UUID,
    decision_digest VARCHAR(64),
    hold_state VARCHAR(16) NOT NULL,
    confirmed_at TIMESTAMP WITH TIME ZONE,
    tenant_id UUID NOT NULL,
    org_id UUID NOT NULL,
    user_id UUID NOT NULL,
    id UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_skill_installations_org_id_organizations FOREIGN KEY(org_id, tenant_id)
REFERENCES organizations (id, tenant_id) ON DELETE CASCADE,
    FOREIGN KEY(inspection_id, intake_id, tenant_id, org_id, user_id) REFERENCES
skill_inspections (id, intake_id, tenant_id, org_id, user_id),
    CONSTRAINT uq_skill_installation_revision UNIQUE (skill_id, revision_id),
    FOREIGN KEY(skill_id) REFERENCES skills (id) ON DELETE CASCADE,
    FOREIGN KEY(revision_id) REFERENCES skill_revisions (id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)

""")
    op.drop_constraint("ck_approval_requests_source", "approval_requests", type_="check")
    op.create_check_constraint(
        "ck_approval_requests_source",
        "approval_requests",
        """source IN
('chat','trigger','api','subagent','workflow','registration','room','skill_intake')""",
    )
    op.drop_constraint("ck_approval_requests_kind", "approval_requests", type_="check")
    op.create_check_constraint(
        "ck_approval_requests_kind",
        "approval_requests",
        """kind IN ('tool','business','registration','skill_intake_review')""",
    )
    op.drop_constraint("ck_approval_requests_shape", "approval_requests", type_="check")
    op.create_check_constraint(
        "ck_approval_requests_shape",
        "approval_requests",
        """(kind = 'tool' AND conversation_id IS NOT NULL AND run_id IS NOT NULL) OR (kind =
'business' AND workflow_step_run_id IS NOT NULL) OR (kind='skill_intake_review' AND
source='skill_intake' AND resource_id IS NOT NULL AND org_id IS NOT NULL AND run_id IS NULL) OR
(kind = 'registration' AND resource_type IS NOT NULL AND resource_id IS NOT NULL)""",
    )

    op.execute("""CREATE UNIQUE INDEX uq_intake_pending ON approval_requests(resource_id)
                WHERE kind='skill_intake_review' AND status='pending'""")
    op.execute("""ALTER TABLE approval_requests ADD COLUMN skill_intake_id UUID REFERENCES
skill_intakes(id) ON DELETE CASCADE,
        ADD CONSTRAINT ck_intake_link CHECK ((kind='skill_intake_review' AND
source='skill_intake' AND skill_intake_id IS NOT NULL AND resource_id=skill_intake_id)
        OR (kind<>'skill_intake_review' AND source<>'skill_intake' AND skill_intake_id IS NULL))""")
    op.execute("""
CREATE TABLE platform_skill_inspections (
    id UUID PRIMARY KEY, version_id UUID NOT NULL, fingerprint VARCHAR(64) NOT NULL,
    content_hash VARCHAR(64) NOT NULL, report JSON NOT NULL, report_digest VARCHAR(64) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT now() NOT NULL, updated_at TIMESTAMPTZ DEFAULT now() NOT NULL
)
""")
    op.execute("""
CREATE TABLE skill_catalog_verdicts (
    version_id UUID PRIMARY KEY,
    inspection_id UUID NOT NULL REFERENCES platform_skill_inspections(id),
    content_hash VARCHAR(64) NOT NULL, profile_digest VARCHAR(64) NOT NULL,
    fingerprint VARCHAR(64) NOT NULL, status VARCHAR(16) NOT NULL, expires_at TIMESTAMPTZ NOT NULL
)
""")
    quote = op.get_bind().dialect.identifier_preparer.quote
    for name in TABLES:
        for sql in create_policy_sql(quote, table_policy(quote, name)):
            op.execute(sql)
    for sql in enable_sql(quote, TABLES):
        op.execute(sql)


def downgrade() -> None:
    if op.get_bind().scalar(
        text(
            "SELECT EXISTS (SELECT 1 FROM skill_intakes) "
            "OR EXISTS (SELECT 1 FROM platform_skill_inspections)"
        )
    ):
        raise RuntimeError("keep referenced inspection evidence")
    op.drop_index("uq_intake_pending", table_name="approval_requests")
    op.drop_column("approval_requests", "skill_intake_id")
    op.drop_constraint("ck_approval_requests_source", "approval_requests", type_="check")
    op.create_check_constraint(
        "ck_approval_requests_source",
        "approval_requests",
        """source IN ('chat','trigger','api','subagent','workflow','registration','room')""",
    )
    op.drop_constraint("ck_approval_requests_kind", "approval_requests", type_="check")
    op.create_check_constraint(
        "ck_approval_requests_kind",
        "approval_requests",
        """kind IN ('tool','business','registration')""",
    )
    op.drop_constraint("ck_approval_requests_shape", "approval_requests", type_="check")
    op.create_check_constraint(
        "ck_approval_requests_shape",
        "approval_requests",
        """(kind = 'tool' AND conversation_id IS NOT NULL AND run_id IS NOT NULL) OR (kind =
'business' AND workflow_step_run_id IS NOT NULL) OR (kind = 'registration' AND resource_type IS
NOT NULL AND resource_id IS NOT NULL)""",
    )

    for name in reversed(TABLES):
        op.drop_table(name)
