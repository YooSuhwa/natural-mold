"""Keep existing credential choices when a member connects multiple accounts."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_policies import (
    create_policy_sql,
    enable_sql,
    legacy_oauth_policy,
    table_policy,
)

revision = "gw04_connection_profiles"
down_revision = "gw03_receipt_outcome"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        sa.text("""
        CREATE TABLE connection_profiles (
          id uuid CONSTRAINT pk_connection_profiles PRIMARY KEY,
          tenant_id uuid NOT NULL, org_id uuid NOT NULL,
          user_id uuid NOT NULL CONSTRAINT fk_connection_profiles_user_id_users REFERENCES
            users(id) ON DELETE CASCADE,
          provider_key varchar(40) NOT NULL DEFAULT 'moldy',
          definition_key varchar(80) NOT NULL,
          label varchar(80) NOT NULL,
          credential_id uuid CONSTRAINT fk_connection_profiles_credential_id_credentials
            REFERENCES credentials(id) ON DELETE RESTRICT,
          external_account_ref varchar(200),
          account_hint varchar(200),
          is_default boolean NOT NULL DEFAULT false,
          status varchar(20) NOT NULL DEFAULT 'active' CONSTRAINT ck_connection_profiles_status
            CHECK (status IN ('pending','active','auth_needed','revoked')),
          revision integer NOT NULL DEFAULT 1,
          credential_revision integer NOT NULL DEFAULT 1,
          created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT
            now(),
          CONSTRAINT fk_connection_profiles_org_id_organizations FOREIGN KEY (org_id, tenant_id)
            REFERENCES organizations(id, tenant_id) ON DELETE CASCADE,
          CONSTRAINT ck_connection_profiles_owner CHECK (
          (provider_key = 'moldy' AND (credential_id IS NOT NULL OR status = 'pending') AND
            external_account_ref IS NULL)
            OR (provider_key <> 'moldy' AND credential_id IS NULL)),
          CONSTRAINT uq_connection_profiles_label UNIQUE (org_id, user_id, provider_key,
            definition_key, label)
        )
    """)
    )
    op.execute(
        sa.text("""
        CREATE UNIQUE INDEX uq_connection_profiles_external_default ON connection_profiles
          (org_id, user_id, provider_key, definition_key)
          WHERE is_default AND provider_key <> 'moldy'
    """)
    )
    op.execute(
        sa.text("""
        ALTER TABLE resource_credential_bindings
          ADD COLUMN profile_id uuid CONSTRAINT fk_resource_credential_bindings_profile_id
            REFERENCES connection_profiles(id) ON DELETE RESTRICT,
          ADD COLUMN is_default boolean NOT NULL DEFAULT true
    """)
    )
    op.execute(
        sa.text("""
        WITH candidates AS (
          SELECT b.tenant_id, b.org_id, b.user_id, c.definition_key, c.id, c.status,
            left(c.name, 70) || CASE WHEN row_number() OVER w = 1 THEN ''
              ELSE ' ' || row_number() OVER w END AS label
          FROM (SELECT DISTINCT tenant_id, org_id, user_id, credential_id
                  FROM resource_credential_bindings) b
          JOIN credentials c ON c.id = b.credential_id
          WINDOW w AS (PARTITION BY b.org_id, b.user_id, c.definition_key, left(c.name, 70)
            ORDER BY c.id)
        ), ranked AS (
          SELECT *, count(*) OVER (PARTITION BY org_id, user_id, definition_key, label) AS copies
          FROM candidates
        )
        INSERT INTO connection_profiles
          (id, tenant_id, org_id, user_id, definition_key, label, credential_id, status)
        SELECT gen_random_uuid(), tenant_id, org_id, user_id, definition_key,
               CASE WHEN copies = 1 THEN label ELSE left(label, 40) || ' (' || id || ')' END,
               id, CASE status WHEN 'active' THEN 'active' WHEN 'disabled' THEN 'revoked'
                       ELSE 'auth_needed' END
        FROM ranked
    """)
    )
    op.execute(
        sa.text("""
        UPDATE resource_credential_bindings b SET profile_id = p.id FROM connection_profiles p
         WHERE p.org_id = b.org_id AND p.user_id = b.user_id AND p.credential_id = b.credential_id
    """)
    )
    op.execute(
        sa.text("""
          DO $$ BEGIN IF EXISTS (SELECT 1 FROM resource_credential_bindings WHERE profile_id IS
            NULL) THEN
          RAISE EXCEPTION 'binding without a profile'; END IF; END $$
    """)
    )
    op.execute(
        sa.text("""
          ALTER TABLE resource_credential_bindings DROP CONSTRAINT
            uq_resource_credential_bindings_user_resource
    """)
    )
    op.execute(
        sa.text("""
        CREATE UNIQUE INDEX uq_resource_credential_bindings_default ON resource_credential_bindings
          (org_id, user_id, resource_type, resource_id) WHERE is_default
    """)
    )
    op.execute(
        sa.text("""
        CREATE UNIQUE INDEX uq_resource_credential_bindings_profile ON resource_credential_bindings
          (org_id, user_id, resource_type, resource_id, profile_id)
    """)
    )
    op.execute(
        sa.text("""
        ALTER TABLE credential_oauth_states
          ALTER COLUMN credential_id DROP NOT NULL,
          ADD COLUMN profile_id uuid CONSTRAINT fk_credential_oauth_states_profile
            REFERENCES connection_profiles(id) ON DELETE CASCADE,
          ADD CONSTRAINT ck_credential_oauth_states_target CHECK (credential_id IS NOT NULL OR
            profile_id IS NOT NULL)
    """)
    )
    quote = op.get_bind().dialect.identifier_preparer.quote
    for name in ("connection_profiles", "credential_oauth_states"):
        for statement in create_policy_sql(quote, table_policy(quote, name)):
            op.execute(sa.text(statement))
    if settings.db_rls_enabled:
        for statement in enable_sql(quote, ("connection_profiles",)):
            op.execute(sa.text(statement))


def downgrade() -> None:
    bind = op.get_bind()
    blocked = bind.scalar(
        sa.text("""
        SELECT EXISTS (
            SELECT 1 FROM resource_credential_bindings WHERE NOT is_default
            UNION ALL
            SELECT 1 FROM credential_oauth_states WHERE credential_id IS NULL
            UNION ALL
            SELECT 1 FROM connection_profiles AS p
            WHERE p.provider_key <> 'moldy' OR p.revision <> 1 OR p.credential_revision <> 1
               OR NOT EXISTS (SELECT 1 FROM resource_credential_bindings b WHERE b.profile_id=p.id)
        )
    """)
    )
    if blocked:
        raise RuntimeError("Connection profiles in use cannot be represented by the old schema")
    quote = bind.dialect.identifier_preparer.quote
    for statement in create_policy_sql(quote, legacy_oauth_policy(quote)):
        op.execute(sa.text(statement))
    op.drop_constraint("ck_credential_oauth_states_target", "credential_oauth_states")
    op.drop_column("credential_oauth_states", "profile_id")
    op.alter_column("credential_oauth_states", "credential_id", nullable=False)
    op.drop_index("uq_resource_credential_bindings_profile")
    op.drop_index("uq_resource_credential_bindings_default")
    op.create_unique_constraint(
        "uq_resource_credential_bindings_user_resource",
        "resource_credential_bindings",
        ["org_id", "user_id", "resource_type", "resource_id"],
    )
    op.drop_column("resource_credential_bindings", "profile_id")
    op.drop_column("resource_credential_bindings", "is_default")
    op.drop_table("connection_profiles")
