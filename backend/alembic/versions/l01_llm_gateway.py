"""Keep running totals per budget period and the evidence of every model send."""

import sqlalchemy as sa

from alembic import op

revision = "l01_llm_gateway"
down_revision = "c448_mcp_call_timeout"
branch_labels = None
depends_on = None

SYSTEM = "('memory_index','health_check','llm_system')"
MONEY = sa.Numeric(20, 8)
TOTALS = (
    ("execution_budget_periods", "held"),
    ("execution_budget_periods", "posted"),
    ("execution_reservation_scopes", "drawn"),
)
CACHE_PRICES = ("cost_per_cache_read_token", "cost_per_cache_write_token")
BACKFILL = (
    """
    UPDATE execution_budget_periods p SET held = coalesce((
        SELECT sum(a.allocated - a.released - a.drawn)
        FROM execution_reservation_scopes a
        JOIN execution_reservations r ON r.reservation_id = a.reservation_id
        WHERE a.tenant_id = p.tenant_id AND a.period_id = p.period_id
          AND r.state IN ('reserved', 'dispatching', 'unknown')
    ), 0)
    """,
    """
    UPDATE execution_budget_periods p SET posted = coalesce((
        SELECT sum(d.total_cost_usd) FROM daily_spend_agent d
        WHERE d.agent_id::text = p.subject_key
          AND d.date >= (p.period_start AT TIME ZONE 'UTC')::date
          AND d.date < (p.period_end AT TIME ZONE 'UTC')::date
    ), 0)
    WHERE p.period_kind IN ('week', 'month') AND p.axis = 'agent'
    """,
    """
    UPDATE execution_budget_periods p SET posted = coalesce((
        SELECT sum(d.total_cost_usd) FROM daily_spend_user d
        WHERE d.tenant_id = p.tenant_id
          AND CASE p.axis
              WHEN 'org' THEN d.org_id::text = p.subject_key
              WHEN 'user' THEN d.org_id::text || '/' || d.user_id::text = p.subject_key
              ELSE true END
          AND d.date >= (p.period_start AT TIME ZONE 'UTC')::date
          AND d.date < (p.period_end AT TIME ZONE 'UTC')::date
    ), 0) + CASE WHEN p.axis = 'tenant' THEN coalesce((
        SELECT sum(c.amount_usd * c.direction) FROM execution_company_charges c
        WHERE c.tenant_id = p.tenant_id
          AND c.occurred_on >= (p.period_start AT TIME ZONE 'UTC')::date
          AND c.occurred_on < (p.period_end AT TIME ZONE 'UTC')::date
    ), 0) ELSE 0 END
    WHERE p.period_kind IN ('week', 'month') AND p.axis IN ('tenant', 'org', 'user')
    """,
)


def upgrade() -> None:
    for table, name in TOTALS:
        op.add_column(table, sa.Column(name, MONEY, nullable=False, server_default="0"))
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SET LOCAL app.scope = 'platform'")
        op.execute("SET LOCAL app.execution_accounting = 'on'")
        for statement in BACKFILL:
            op.execute(statement)
    for name in CACHE_PRICES:
        op.add_column("models", sa.Column(name, sa.Numeric(12, 8)))
    op.add_column("conversation_runs", sa.Column("llm_path", sa.String(16)))
    op.add_column("conversation_runs", sa.Column("llm_fallback_reason", sa.String(160)))
    op.add_column(
        "execution_reservations",
        sa.Column("quote_kind", sa.String(16), nullable=False, server_default="fixed"),
    )
    op.create_check_constraint(
        "ck_execution_reservations_quote_kind",
        "execution_reservations",
        "quote_kind IN ('fixed','estimate')",
    )
    for column in (
        sa.Column("purpose", sa.String(32)),
        sa.Column("model_id", sa.Uuid()),
        sa.Column("route_key", sa.String(64)),
        sa.Column("transport", sa.String(16)),
        sa.Column("error_kind", sa.String(32)),
        sa.Column("http_status", sa.Integer()),
        sa.Column("provider_request_id", sa.String(200)),
        sa.Column("response_model", sa.String(200)),
        sa.Column("first_token_ms", sa.Integer()),
        sa.Column("latency_ms", sa.Integer()),
        sa.Column("tokens_in", sa.Integer()),
        sa.Column("tokens_out", sa.Integer()),
        sa.Column("tokens_cached", sa.Integer()),
        sa.Column("cost_source", sa.String(16)),
        sa.Column("lost_amount", sa.Numeric(20, 8)),
    ):
        op.add_column("execution_attempts", column)
    op.create_foreign_key(
        "fk_execution_attempts_model",
        "execution_attempts",
        "models",
        ["model_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(
        "ck_execution_attempts_cost_source",
        "execution_attempts",
        "cost_source IN ('provider','catalog','estimate','unknown')",
    )
    for table, kind in (
        ("execution_requests", "source_kind"),
        ("execution_participants", "run_source"),
    ):
        op.alter_column(table, "caller_user_id", existing_type=sa.Uuid(), nullable=True)
        op.create_check_constraint(
            f"ck_{table}_caller", table, f"caller_user_id IS NOT NULL OR {kind} IN {SYSTEM}"
        )
    for table in ("spend_events", "token_usages"):
        op.add_column(table, sa.Column("purpose", sa.String(32)))
        op.add_column(table, sa.Column("cost_source", sa.String(16)))


def downgrade() -> None:
    systems = f"source_kind IN {SYSTEM}"
    if op.get_bind().scalar(
        sa.text(
            f"SELECT 1 FROM execution_requests WHERE {systems} AND caller_user_id IS NULL LIMIT 1"
        )
    ):
        raise RuntimeError("model calls without a person exist; keep l01_llm_gateway")
    op.drop_column("conversation_runs", "llm_fallback_reason")
    op.drop_column("conversation_runs", "llm_path")
    for name in CACHE_PRICES:
        op.drop_column("models", name)
    for table, name in reversed(TOTALS):
        op.drop_column(table, name)
    for table in ("token_usages", "spend_events"):
        op.drop_column(table, "cost_source")
        op.drop_column(table, "purpose")
    for table in ("execution_participants", "execution_requests"):
        op.drop_constraint(f"ck_{table}_caller", table, type_="check")
        op.alter_column(table, "caller_user_id", existing_type=sa.Uuid(), nullable=False)
    for name in (
        "lost_amount",
        "cost_source",
        "tokens_cached",
        "tokens_out",
        "tokens_in",
        "latency_ms",
        "first_token_ms",
        "response_model",
        "provider_request_id",
        "http_status",
        "error_kind",
        "transport",
        "route_key",
        "model_id",
        "purpose",
    ):
        op.drop_column("execution_attempts", name)
    op.drop_column("execution_reservations", "quote_kind")
