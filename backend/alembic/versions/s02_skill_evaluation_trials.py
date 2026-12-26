import sqlalchemy as sa

from alembic import op
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "s02_skill_evaluation_trials"
down_revision = "c448_mcp_call_timeout"
branch_labels = None
depends_on = None

RUNS = "skill_evaluation_runs"
TRIALS = "skill_evaluation_trials"
CLEANUPS = "skill_evaluation_cleanups"


def upgrade() -> None:
    op.add_column(RUNS, sa.Column("kind", sa.String(16), nullable=False, server_default="answer"))
    op.add_column(
        RUNS, sa.Column("cleanup_pending", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.create_check_constraint("ck_skill_evaluation_runs_kind", RUNS, "kind IN ('answer','agent')")
    op.create_unique_constraint("uq_skill_evaluation_runs_id_user", RUNS, ["id", "user_id"])
    op.create_index(
        "ix_skill_evaluation_runs_skill_kind_created", RUNS, ["skill_id", "kind", "created_at"]
    )
    op.create_table(
        TRIALS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("case_index", sa.Integer(), nullable=False),
        sa.Column("repeat_index", sa.Integer(), nullable=False),
        sa.Column("arm", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reason_code", sa.String(40)),
        sa.Column("passed", sa.Boolean()),
        sa.Column("scores", sa.JSON()),
        sa.Column("checks", sa.JSON()),
        sa.Column("grade", sa.JSON()),
        sa.Column("record", sa.JSON()),
        sa.Column("files", sa.JSON()),
        sa.Column("tokens_in", sa.Integer()),
        sa.Column("tokens_out", sa.Integer()),
        sa.Column("model_calls", sa.Integer()),
        sa.Column("command_count", sa.Integer()),
        sa.Column("duration_ms", sa.Integer()),
        sa.Column("cost_usd", sa.Numeric(20, 8)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("completed_at", sa.DateTime()),
        sa.ForeignKeyConstraint(
            ["run_id", "user_id"],
            ["skill_evaluation_runs.id", "skill_evaluation_runs.user_id"],
            name="fk_skill_evaluation_trials_run",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "run_id", "case_index", "repeat_index", "arm", name="uq_skill_evaluation_trials_slot"
        ),
        sa.UniqueConstraint(
            "id",
            "run_id",
            "tenant_id",
            "org_id",
            "user_id",
            name="uq_skill_evaluation_trials_scope",
        ),
        sa.CheckConstraint("case_index BETWEEN 0 AND 49", name="ck_skill_evaluation_trial_case"),
        sa.CheckConstraint("repeat_index BETWEEN 0 AND 2", name="ck_skill_evaluation_trial_repeat"),
        sa.CheckConstraint(
            "arm IN ('with_skill', 'without_skill')", name="ck_skill_evaluation_trial_arm"
        ),
        sa.CheckConstraint(
            "status IN ('running','completed','failed','unmeasured')",
            name="ck_skill_evaluation_trial_status",
        ),
        sa.CheckConstraint(
            "tokens_in >= 0 AND tokens_out >= 0 AND model_calls >= 0 AND command_count >= 0 "
            "AND duration_ms >= 0 AND cost_usd >= 0",
            name="ck_skill_evaluation_trial_measurements",
        ),
    )
    op.create_table(
        CLEANUPS,
        sa.Column("resource_key", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("trial_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("resource_type", sa.String(16), nullable=False),
        sa.Column("sandbox_id", sa.String(128)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["trial_id", "run_id", "tenant_id", "org_id", "user_id"],
            [
                "skill_evaluation_trials.id",
                "skill_evaluation_trials.run_id",
                "skill_evaluation_trials.tenant_id",
                "skill_evaluation_trials.org_id",
                "skill_evaluation_trials.user_id",
            ],
            name="fk_skill_evaluation_cleanups_trial",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "resource_type IN ('workspace', 'sandbox') "
            "AND (resource_type = 'sandbox' OR sandbox_id IS NULL)",
            name="ck_skill_evaluation_cleanup_resource",
        ),
    )
    op.create_index("ix_skill_evaluation_cleanups_run_created", CLEANUPS, ["run_id", "created_at"])
    _install_guards()
    db = op.get_bind()
    quote = db.dialect.identifier_preparer.quote
    for name in (TRIALS, CLEANUPS):
        for sql in create_policy_sql(quote, table_policy(quote, name)):
            op.execute(sql)
    if db.scalar(
        sa.text("SELECT relrowsecurity FROM pg_class WHERE oid = 'skill_evaluation_runs'::regclass")
    ):
        for sql in enable_sql(quote, (TRIALS, CLEANUPS)):
            op.execute(sql)


def _install_guards() -> None:
    op.execute("""
        CREATE FUNCTION skill_eval_run_identity_guard() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
        BEGIN
          IF TG_OP = 'INSERT' THEN
            IF NEW.kind = 'agent' AND NOT EXISTS (
              SELECT 1 FROM public.skills AS s
              JOIN public.skill_evaluation_sets AS es ON es.skill_id = s.id
              WHERE s.id = NEW.skill_id AND es.id = NEW.evaluation_set_id
                AND s.user_id = NEW.user_id AND es.user_id = NEW.user_id
                AND s.tenant_id IS NOT NULL AND s.org_id IS NOT NULL AND NOT s.is_system
              FOR KEY SHARE OF s, es
            ) THEN
              RAISE EXCEPTION 'invalid evaluation owner' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
          END IF;
          IF OLD.kind IS DISTINCT FROM NEW.kind OR (OLD.kind = 'agent' AND
             ROW(OLD.id, OLD.user_id, OLD.skill_id, OLD.evaluation_set_id) IS DISTINCT FROM
             ROW(NEW.id, NEW.user_id, NEW.skill_id, NEW.evaluation_set_id)) THEN
            RAISE EXCEPTION 'immutable evaluation identity' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION skill_eval_run_identity_guard() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER skill_eval_run_identity
          BEFORE INSERT OR UPDATE OF kind, id, skill_id, evaluation_set_id, user_id
          ON skill_evaluation_runs FOR EACH ROW EXECUTE FUNCTION skill_eval_run_identity_guard()
    """)
    op.execute("""
        CREATE FUNCTION skill_eval_transfer_guard() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
        BEGIN
          IF ROW(OLD.tenant_id, OLD.org_id) IS DISTINCT FROM ROW(NEW.tenant_id, NEW.org_id)
             AND EXISTS (
               SELECT 1 FROM public.skill_evaluation_runs AS r
               WHERE r.skill_id = OLD.id AND r.kind = 'agent'
             ) THEN
            RAISE EXCEPTION 'private evaluation scope cannot be moved' USING ERRCODE = '23514';
          END IF;
          IF ROW(OLD.user_id, OLD.is_system) IS DISTINCT FROM ROW(NEW.user_id, NEW.is_system)
             AND EXISTS (
               SELECT 1 FROM public.skill_evaluation_runs AS r
               WHERE r.skill_id = OLD.id AND r.user_id = OLD.user_id AND r.kind = 'agent'
                 AND (r.status NOT IN ('completed','cancelled','failed') OR r.cleanup_pending
                      OR r.run_config->>'payload_expired' IS DISTINCT FROM 'true')
             ) THEN
            RAISE EXCEPTION 'private evaluation must be retired' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION skill_eval_transfer_guard() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER skill_eval_transfer BEFORE UPDATE OF user_id, org_id, tenant_id, is_system
          ON skills FOR EACH ROW EXECUTE FUNCTION skill_eval_transfer_guard()
    """)
    op.execute("""
        CREATE FUNCTION skill_eval_trial_identity_guard() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
        BEGIN
          IF TG_OP = 'UPDATE' THEN
            IF ROW(OLD.id, OLD.run_id, OLD.tenant_id, OLD.org_id, OLD.user_id,
                   OLD.case_index, OLD.repeat_index, OLD.arm) IS DISTINCT FROM
               ROW(NEW.id, NEW.run_id, NEW.tenant_id, NEW.org_id, NEW.user_id,
                   NEW.case_index, NEW.repeat_index, NEW.arm) THEN
              RAISE EXCEPTION 'immutable trial identity' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
          END IF;
          IF (SELECT relrowsecurity FROM pg_class WHERE oid = TG_RELID)
             AND current_setting('app.scope', true) IS DISTINCT FROM 'platform'
             AND (nullif(current_setting('app.scope', true), '') IS NOT NULL OR
             OLD.tenant_id IS DISTINCT FROM
                 nullif(current_setting('app.tenant_id',true),'')::uuid OR
             OLD.org_id IS DISTINCT FROM nullif(current_setting('app.org_id',true),'')::uuid OR
             OLD.user_id IS DISTINCT FROM nullif(current_setting('app.user_id',true),'')::uuid) THEN
            RAISE EXCEPTION 'private trial scope required' USING ERRCODE = '42501';
          END IF;
          RETURN OLD;
        END
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION skill_eval_trial_identity_guard() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER skill_eval_trial_identity BEFORE UPDATE OR DELETE
          ON skill_evaluation_trials FOR EACH ROW EXECUTE FUNCTION skill_eval_trial_identity_guard()
    """)
    op.execute("""
        CREATE FUNCTION skill_eval_cleanup_identity_guard() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
        BEGIN
          IF ROW(OLD.resource_key, OLD.resource_type, OLD.run_id, OLD.trial_id,
                 OLD.tenant_id, OLD.org_id, OLD.user_id) IS DISTINCT FROM
             ROW(NEW.resource_key, NEW.resource_type, NEW.run_id, NEW.trial_id,
                 NEW.tenant_id, NEW.org_id, NEW.user_id) OR
             (OLD.sandbox_id IS NOT NULL AND NEW.sandbox_id IS DISTINCT FROM OLD.sandbox_id) THEN
            RAISE EXCEPTION 'immutable cleanup identity' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION skill_eval_cleanup_identity_guard() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER skill_eval_cleanup_identity BEFORE UPDATE
          ON skill_evaluation_cleanups FOR EACH ROW
          EXECUTE FUNCTION skill_eval_cleanup_identity_guard()
    """)


def downgrade() -> None:
    op.execute("SET LOCAL row_security = off")
    op.execute("""
        LOCK TABLE skill_evaluation_runs, skill_evaluation_trials, skill_evaluation_cleanups
        IN ACCESS EXCLUSIVE MODE
    """)
    if op.get_bind().scalar(
        sa.text("""
        SELECT EXISTS (SELECT 1 FROM skill_evaluation_runs WHERE kind = 'agent' OR cleanup_pending)
            OR EXISTS (SELECT 1 FROM skill_evaluation_trials)
            OR EXISTS (SELECT 1 FROM skill_evaluation_cleanups)
    """)
    ):
        raise RuntimeError("agent evaluation data must be retained")
    op.drop_table(CLEANUPS)
    op.drop_table(TRIALS)
    op.execute("DROP TRIGGER skill_eval_transfer ON skills")
    op.execute("DROP FUNCTION skill_eval_transfer_guard()")
    op.execute("DROP FUNCTION skill_eval_cleanup_identity_guard()")
    op.execute("DROP FUNCTION skill_eval_trial_identity_guard()")
    op.execute("DROP TRIGGER skill_eval_run_identity ON skill_evaluation_runs")
    op.execute("DROP FUNCTION skill_eval_run_identity_guard()")
    op.drop_index("ix_skill_evaluation_runs_skill_kind_created", table_name=RUNS)
    op.drop_constraint("uq_skill_evaluation_runs_id_user", RUNS, type_="unique")
    op.drop_constraint("ck_skill_evaluation_runs_kind", RUNS, type_="check")
    op.drop_column(RUNS, "cleanup_pending")
    op.drop_column(RUNS, "kind")
