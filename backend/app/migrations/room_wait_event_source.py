"""i77 trigger definitions for requester-only Room interrupt transitions."""

from typing import Literal

type _Source = Literal["wait", "approval"]

_TABLES: dict[_Source, str] = {"wait": "room_question_waits", "approval": "approval_requests"}


def _transition(source: _Source, *, insert: bool) -> str:
    if insert:
        return "NEW.status = 'pending'"
    if source == "approval":
        return """OLD.status = 'pending' AND NEW.status IN
            ('approved', 'edited', 'rejected', 'expired', 'canceled')
            AND OLD.room_assignment_id = NEW.room_assignment_id
            AND OLD.decider_user_id = NEW.decider_user_id"""
    return """((OLD.status = 'pending' AND NEW.status IN ('answered', 'expired', 'canceled'))
               OR (OLD.status = 'answered' AND NEW.status IN ('resumed', 'expired', 'canceled')))
            AND OLD.assignment_id = NEW.assignment_id AND OLD.kind = NEW.kind
            AND OLD.target_user_id = NEW.target_user_id"""


def _capture(source: _Source, *, insert: bool) -> str:
    if source == "approval":
        assignment = "NEW.room_assignment_id"
        reason = "'approval'"
        source_scope = """NEW.source = 'room' AND NEW.kind = 'tool' AND NEW.agent_id = a.agent_id
            AND NEW.subject_user_id = r.requester_user_id
            AND NEW.requester_user_id = r.requester_user_id
            AND NEW.decider_user_id = r.requester_user_id"""
    else:
        assignment = "NEW.assignment_id"
        reason = "NEW.kind"
        source_scope = """NEW.room_id = a.room_id AND NEW.request_id = r.id
            AND NEW.task_id = a.task_id
            AND NEW.target_user_id = r.requester_user_id
            AND NEW.kind IN ('question', 'connection')"""
    version = "1" if insert else "2"
    if source == "wait" and not insert:
        version = "CASE WHEN OLD.status = 'answered' THEN 3 ELSE 2 END"
    same_origin = (
        ""
        if insert
        else """
        AND OLD.id = NEW.id AND OLD.run_id = NEW.run_id
        AND OLD.conversation_id = NEW.conversation_id
        AND OLD.tenant_id = NEW.tenant_id AND OLD.org_id = NEW.org_id"""
    )
    # The outbox's lock-free insert participates in the originating decision transaction. The
    # source query only selects identifiers, typed state and scope from the admitted assignment.
    return f"""INSERT INTO room_assignment_status_outbox
        (tenant_id, org_id, room_id, assignment_id, request_id, attempt_no, is_current, status,
         wait_reason, origin_kind, origin_id, object_version, recipient_user_id, coarse_changed)
        SELECT a.tenant_id, a.org_id, a.room_id, a.id, r.id, a.attempt_no, a.is_current,
               NEW.status, {reason}, '{source}', NEW.id, {version}, r.requester_user_id, FALSE
        FROM room_assignments a
        JOIN room_requests r ON r.id = a.request_id AND r.room_id = a.room_id
            AND r.org_id = a.org_id AND r.tenant_id = a.tenant_id
        JOIN room_assignment_runs p ON p.assignment_id = a.id AND p.binding_id = a.binding_id
            AND p.task_id = a.task_id AND p.request_id = r.id AND p.room_id = a.room_id
            AND p.tenant_id = a.tenant_id AND p.org_id = a.org_id
        WHERE a.id = {assignment} AND a.org_id = NEW.org_id AND a.tenant_id = NEW.tenant_id
          AND r.member_period_id IS NOT NULL AND p.run_id = NEW.run_id
          AND p.conversation_id = NEW.conversation_id AND ({source_scope})
          AND ({_transition(source, insert=insert)}) {same_origin}"""  # noqa: S608 - fixed DDL


def postgres_trigger_sql() -> tuple[str, ...]:
    statements: list[str] = []
    for source, table in _TABLES.items():
        function = f"capture_room_{source}_status_v1"
        # Separate branches keep OLD inaccessible to the INSERT path.
        statements.append(f"""
            CREATE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF TG_OP = 'INSERT' THEN
                    {_capture(source, insert=True)};
                ELSE
                    {_capture(source, insert=False)};
                END IF;
                RETURN NULL;
            END; $$
        """)
        when = "WHEN (NEW.source = 'room')" if source == "approval" else ""
        statements.append(f"""
            CREATE TRIGGER capture_room_{source}_status
            AFTER INSERT OR UPDATE OF status ON {table}
            FOR EACH ROW {when} EXECUTE FUNCTION {function}()
        """)
    return tuple(statements)


def drop_postgres_trigger_sql() -> tuple[str, ...]:
    return tuple(
        statement
        for source, table in _TABLES.items()
        for statement in (
            f"DROP TRIGGER IF EXISTS capture_room_{source}_status ON {table}",
            f"DROP FUNCTION IF EXISTS capture_room_{source}_status_v1()",
        )
    )


def sqlite_trigger_sql() -> tuple[str, ...]:
    return tuple(
        f"""CREATE TRIGGER capture_room_{source}_{event}
            AFTER {"INSERT" if insert else "UPDATE OF status"} ON {table}
            FOR EACH ROW {when} BEGIN {_capture(source, insert=insert)}; END"""
        for source, table in _TABLES.items()
        for when in ("WHEN NEW.source = 'room'" if source == "approval" else "",)
        for event, insert in (("insert", True), ("update", False))
    )


def drop_sqlite_trigger_sql() -> tuple[str, ...]:
    return tuple(
        f"DROP TRIGGER IF EXISTS capture_room_{source}_{event}"
        for source in _TABLES
        for event in ("insert", "update")
    )
