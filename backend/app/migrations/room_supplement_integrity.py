"""Source witnesses and write-once model-dispatch markers installed by i78."""

_FROZEN = (
    "id",
    "org_id",
    "tenant_id",
    "room_id",
    "request_id",
    "task_id",
    "assignment_id",
    "requester_user_id",
    "member_period_id",
    "receipt_id",
    "body",
    "body_digest",
    "policy_version",
    "policy_semantic_digest",
    "detector_version",
    "placement",
    "sequence_no",
    "created_at",
    "source_run_id",
    "source_input_id",
    "branch_checkpoint_id",
    "interrupt_set_digest",
)

# The physical run may later be removed by the normal retention job. Validate its exact link
# when recording the witness. Never change the witness or block retention of a physical run.
_SOURCE = """
NOT EXISTS (
    SELECT 1 FROM room_command_receipts c
    JOIN room_requests r ON r.id = NEW.request_id AND r.room_id = c.room_id
    JOIN room_member_periods m ON m.id = r.member_period_id AND m.room_id = r.room_id
    WHERE c.id = NEW.receipt_id AND c.room_id = NEW.room_id
      AND c.tenant_id = NEW.tenant_id AND c.org_id = NEW.org_id
      AND c.member_period_id = NEW.member_period_id AND m.id = NEW.member_period_id
      AND c.actor_user_id = NEW.requester_user_id AND r.requester_user_id = c.actor_user_id
      AND m.user_id = c.actor_user_id AND c.operation = 'room_followup'
) OR (NEW.source_run_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM room_assignment_runs a WHERE a.assignment_id = NEW.assignment_id
      AND a.run_id = NEW.source_run_id AND a.input_id = NEW.source_input_id
)) OR NEW.sequence_no != 1 + (SELECT COALESCE(MAX(s.sequence_no), 0) FROM room_supplements s
                               WHERE s.assignment_id = NEW.assignment_id)
   OR NEW.delivery_run_id IS NOT NULL OR NEW.dispatched_at IS NOT NULL
   OR NEW.review_required_at IS NOT NULL
"""

_UPDATE = " OR ".join(f"NEW.{column} IS DISTINCT FROM OLD.{column}" for column in _FROZEN)
_UPDATE += """
 OR (OLD.confirmed_reply_digest IS NOT NULL AND
     NEW.confirmed_reply_digest IS DISTINCT FROM OLD.confirmed_reply_digest)
 OR (OLD.delivery_run_id IS NOT NULL AND NEW.delivery_run_id IS DISTINCT FROM OLD.delivery_run_id)
 OR (OLD.review_required_at IS NOT NULL AND (
    NEW.review_required_at IS DISTINCT FROM OLD.review_required_at OR
    NEW.delivery_run_id IS DISTINCT FROM OLD.delivery_run_id))
 OR (OLD.dispatched_at IS NOT NULL AND (NEW.dispatched_at IS DISTINCT FROM OLD.dispatched_at
    OR NEW.dispatched_run_id IS DISTINCT FROM OLD.dispatched_run_id
    OR NEW.dispatched_model_call_id IS DISTINCT FROM OLD.dispatched_model_call_id))
 OR (NEW.delivery_run_id IS NOT NULL AND OLD.delivery_run_id IS NULL AND NOT EXISTS (
     SELECT 1 FROM room_assignment_runs a WHERE a.assignment_id = NEW.assignment_id
       AND a.run_id = NEW.delivery_run_id AND a.parent_run_id = NEW.source_run_id
 ))
 OR (NEW.dispatched_at IS NOT NULL AND OLD.dispatched_at IS NULL AND NOT EXISTS (
    SELECT 1 FROM room_assignment_runs a WHERE a.assignment_id = NEW.assignment_id
      AND a.run_id = NEW.dispatched_run_id
 ))
"""
_PIN = """
NEW.supplement_id IS DISTINCT FROM OLD.supplement_id OR
(OLD.requester_supplement_consumed AND NOT NEW.requester_supplement_consumed)
"""

_GUARDS = (
    ("ck_room_supplement_origin", "room_supplements", "INSERT", _SOURCE),
    ("ck_room_supplement_immutable", "room_supplements", "UPDATE", _UPDATE),
    ("ck_room_assignment_supplement_immutable", "room_assignments", "UPDATE", _PIN),
)


def _predicate(table: str, event: str, test: str, *, postgres: bool) -> str:
    if table != "room_supplements" or event != "UPDATE":
        return test
    invalid = "!~ '^[0-9a-f]{64}$'" if postgres else "GLOB '*[^0-9a-f]*'"
    return f"({test}) OR (NEW.confirmed_reply_digest {invalid})"


def sqlite_triggers() -> list[str]:
    return [
        f"CREATE TRIGGER {name} BEFORE {event} ON {table} FOR EACH ROW "
        f"WHEN ({_predicate(table, event, test, postgres=False)}) "
        "BEGIN SELECT RAISE(ABORT, 'Invalid Room supplement'); END"
        for name, table, event, test in _GUARDS
    ]


def postgres_triggers(quoted_schema: str) -> list[str]:
    statements = []
    for name, table, event, test in _GUARDS:
        # PostgreSQL trigger WHEN does not allow subqueries. Check the frozen source in the
        # invoker's active schema/tenant so an invisible source can never authorize a write.
        condition = _predicate(table, event, test, postgres=True)
        statements.append(f"""
            CREATE FUNCTION moldy_{name}() RETURNS trigger LANGUAGE plpgsql
            SET search_path = pg_catalog, {quoted_schema}, pg_temp AS $fn$
            BEGIN
              IF {condition} THEN
                RAISE EXCEPTION 'Invalid Room supplement' USING ERRCODE = '23514';
              END IF;
              RETURN NEW;
            END;
            $fn$
        """)
        statements.append(
            f"CREATE TRIGGER {name} BEFORE {event} ON {table} FOR EACH ROW "
            f"EXECUTE FUNCTION moldy_{name}()"
        )
    return statements


def drop_triggers(*, postgres: bool) -> list[str]:
    statements = []
    for name, table, _, _ in _GUARDS:
        statements.append(f"DROP TRIGGER IF EXISTS {name}" + (f" ON {table}" if postgres else ""))
        if postgres:
            statements.append(f"DROP FUNCTION IF EXISTS moldy_{name}()")
    return statements
