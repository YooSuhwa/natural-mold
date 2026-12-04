"""DDL for the immutable i77 assignment transition sources."""

from typing import Final

TABLE: Final = "room_assignment_status_outbox"
_REASONS = "'turn','budget','held','stop','result_unknown','approval','question','connection'"
_COLUMNS = (
    "tenant_id, org_id, room_id, request_id, assignment_id, attempt_no, is_current, "
    "status, wait_reason, origin_kind, origin_id, coarse_changed"
)


def _reason(alias: str) -> str:
    return f"CASE WHEN {alias}.wait_reason IN ({_REASONS}) THEN {alias}.wait_reason END"


def _capture(coarse: str) -> str:
    return (
        f"INSERT INTO {TABLE} ({_COLUMNS}) VALUES (NEW.tenant_id, NEW.org_id, NEW.room_id,"  # noqa: S608 - immutable DDL
        " NEW.request_id, NEW.id, NEW.attempt_no, NEW.is_current, NEW.status, "
        f"{_reason('NEW')}, 'assignment', NEW.id, {coarse});"
    )


def postgres_trigger_sql() -> tuple[str, ...]:
    return (
        f"""
        CREATE FUNCTION capture_room_assignment_status() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE coarse boolean := true;
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                coarse := (OLD.status, OLD.is_current) IS DISTINCT FROM
                          (NEW.status, NEW.is_current);
                IF NOT coarse AND ({_reason("OLD")}) IS NOT DISTINCT FROM ({_reason("NEW")}) THEN
                    RETURN NULL;
                END IF;
            END IF;
            {_capture("coarse")}
            RETURN NULL;
        END; $$""",
        "CREATE TRIGGER journal_room_assignment_status AFTER INSERT OR UPDATE OF status, "
        "wait_reason, is_current ON room_assignments FOR EACH ROW "
        "EXECUTE FUNCTION capture_room_assignment_status()",
        f"""CREATE FUNCTION discard_room_status_sources() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN DELETE FROM {TABLE} WHERE room_id=OLD.id AND tenant_id=OLD.tenant_id;
        RETURN NULL; END; $$""",  # noqa: S608 - immutable DDL
        "CREATE TRIGGER discard_room_status_sources AFTER DELETE ON rooms FOR EACH ROW "
        "EXECUTE FUNCTION discard_room_status_sources()",
    )


def sqlite_trigger_sql() -> tuple[str, ...]:
    coarse = "(OLD.status IS NOT NEW.status OR OLD.is_current IS NOT NEW.is_current)"
    return (
        "CREATE TRIGGER journal_room_assignment_insert AFTER INSERT ON room_assignments "
        f"BEGIN {_capture('1')} END",
        "CREATE TRIGGER journal_room_assignment_update AFTER UPDATE OF status, is_current, "
        f"wait_reason ON room_assignments WHEN {coarse} OR ({_reason('OLD')}) "
        f"IS NOT ({_reason('NEW')}) BEGIN {_capture(coarse)} END",
        "CREATE TRIGGER discard_room_status_sources AFTER DELETE ON rooms BEGIN "  # noqa: S608 - immutable DDL
        f"DELETE FROM {TABLE} WHERE room_id=OLD.id AND tenant_id=OLD.tenant_id; END",  # noqa: S608 - immutable DDL
    )


def drop_postgres_trigger_sql() -> tuple[str, ...]:
    return (
        "DROP TRIGGER journal_room_assignment_status ON room_assignments",
        "DROP FUNCTION capture_room_assignment_status()",
        "DROP TRIGGER discard_room_status_sources ON rooms",
        "DROP FUNCTION discard_room_status_sources()",
    )


def drop_sqlite_trigger_sql() -> tuple[str, ...]:
    return tuple(
        f"DROP TRIGGER IF EXISTS {name}"
        for name in (
            "journal_room_assignment_update",
            "journal_room_assignment_insert",
            "discard_room_status_sources",
        )
    )
