"""Keep pre-upgrade companies on their original defaults, including after a reset."""

from alembic import op

revision = "i117_feature_defaults"
down_revision = "i116_merge_docs_wait_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    config = op.get_context().config
    if config is not None and config.attributes.get("fresh_install"):
        return
    op.execute("SET LOCAL app.scope = 'platform'")
    op.execute("""
        UPDATE tenants
        SET settings = jsonb_set(settings::jsonb, '{feature_defaults}', '"legacy"')::json,
            updated_at = clock_timestamp()
        WHERE settings->>'kind' IS DISTINCT FROM 'personal'
          AND NOT settings::jsonb ? 'feature_defaults'
    """)


def downgrade() -> None:
    op.execute("SET LOCAL app.scope = 'platform'")
    op.execute("""
        UPDATE tenants
        SET settings = (settings::jsonb - 'feature_defaults')::json,
            updated_at = clock_timestamp()
        WHERE settings->>'feature_defaults' = 'legacy'
    """)
