"""Shared journal rows and queued AG-UI frames have distinct authorization boundaries."""

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "backend/app"
sys.path.insert(0, str(ROOT / "scripts"))

from rooms_contract.system_proofs import matching_uses  # noqa: E402
from rooms_contract.system_scan import named_calls, source_function  # noqa: E402


def test_the_replica_reader_never_selects_an_event_body_or_a_recipient() -> None:
    read = source_function(APP, "services.room_timeline_stream_db.journal_keys")
    [columns] = named_calls(read.body, "select")

    def references_only() -> bool:
        return [ast.unparse(arg) for arg in columns.args] == ["RoomEvent.seq", "RoomEvent.id"]

    assert references_only()
    # Tenant, org, room and watermark predicates are still intact. Changing only the projection
    # to an ORM entity would load the recipient, origin, status and other private fields.
    columns.args[1] = ast.Name(id="RoomEvent", ctx=ast.Load())
    assert not references_only()


def test_public_fanout_query_never_loads_a_recipient_row() -> None:
    project = source_function(APP, "services.room_timeline_fanout.RoomPublicPostFanout._project")
    [where] = named_calls(project.body, "where")

    def public_only() -> bool:
        predicates = {ast.unparse(node) for node in where.args}
        return {"e.audience == 'room'", "e.recipient_user_id.is_(None)"} <= predicates

    assert public_only()
    [recipient] = [
        node
        for node in where.args
        if isinstance(node, ast.Call) and ast.unparse(node) == "e.recipient_user_id.is_(None)"
    ]
    assert isinstance(recipient.func, ast.Attribute)
    recipient.func.attr = "is_not"
    assert not public_only()


def test_fanout_rejects_each_denied_reader_before_loading_the_page() -> None:
    project = source_function(APP, "services.room_timeline_fanout.RoomPublicPostFanout._project")
    [authorize] = [stmt for stmt in project.body if named_calls([stmt], "for_frame")]
    [pair] = [
        stmt
        for stmt in project.body
        if isinstance(stmt, ast.For)
        and ast.unparse(stmt.iter) == "zip(readers, decisions, strict=True)"
    ]
    [filter_readers] = [
        stmt
        for stmt in project.body
        if isinstance(stmt, ast.Assign) and ast.unparse(stmt) == "readers = permitted"
    ]
    [load] = [stmt for stmt in project.body if named_calls([stmt], "project_common_public_posts")]
    assert (
        project.body.index(authorize)
        < project.body.index(pair)
        < project.body.index(filter_readers)
        < project.body.index(load)
    )
    [verdict] = [
        stmt
        for stmt in pair.body
        if isinstance(stmt, ast.If) and ast.unparse(stmt.test) == "denial"
    ]

    def excludes_denied() -> bool:
        return (
            bool(matching_uses(verdict.body, "reader.sub.close(denial)"))
            and not named_calls(verdict.body, "append")
            and bool(matching_uses(verdict.orelse, "permitted.append(reader)"))
        )

    assert excludes_denied()
    verdict.body, verdict.orelse = verdict.orelse, verdict.body
    assert not excludes_denied()


def _checks_before_yield(loop: ast.For) -> bool:
    guarded = False
    sends_frame = False
    for statement in loop.body:
        if any(isinstance(expr, ast.Await) for expr in ast.walk(statement)):
            guarded = False
        if any(
            isinstance(expr, ast.Yield)
            and isinstance(expr.value, ast.Name)
            and expr.value.id == "frame"
            for expr in ast.walk(statement)
        ):
            if not guarded:
                return False
            sends_frame = True
        if not isinstance(statement, ast.If) or not isinstance(statement.test, ast.NamedExpr):
            continue
        guard = statement.test
        if not isinstance(guard.value, ast.Await) or not isinstance(guard.value.value, ast.Call):
            continue
        call = guard.value.value
        if ast.unparse(call) != "self.audience.for_frame(key, sub.member)":
            continue
        guarded = any(
            isinstance(body, ast.Raise)
            and body.exc is not None
            and ast.unparse(body.exc) == f"RoomStreamClosed({ast.unparse(guard.target)})"
            for body in statement.body
        )
    return guarded and sends_frame


def test_stream_checks_each_frame_for_this_subscription_before_sending_it() -> None:
    stream = source_function(APP, "services.room_timeline_transport.RoomTimelineTransport._stream")
    [loop] = [
        node
        for node in ast.walk(stream)
        if isinstance(node, ast.For) and ast.unparse(node.iter) == "group.frames"
    ]
    assert _checks_before_yield(loop)
    [guard] = named_calls(loop.body, "for_frame")
    original = guard.args[1]
    guard.args[1] = ast.Name(id="different_subscription", ctx=ast.Load())
    assert not _checks_before_yield(loop)
    guard.args[1] = original
    # An awaited private reprojection must finish before the final subscriber check.
    [reproject] = [stmt for stmt in loop.body if named_calls([stmt], "_guard_private")]
    [final_check] = [stmt for stmt in loop.body if named_calls([stmt], "for_frame")]
    loop.body.remove(reproject)
    loop.body.insert(loop.body.index(final_check) + 1, reproject)
    assert not _checks_before_yield(loop)
    loop.body.remove(reproject)
    # A guard that executes after a frame was sent cannot protect that frame.
    loop.body.insert(0, ast.Expr(value=ast.Yield(value=ast.Name(id="frame", ctx=ast.Load()))))
    assert not _checks_before_yield(loop)


def test_unknown_or_changed_roster_hints_require_the_same_viewers_exact_projection() -> None:
    batch = source_function(APP, "services.room_timeline_audience.RoomTimelineAudience.batch")
    # Exact projection can be skipped when both the room and assigned work are unchanged.
    # A private send with an active detector still needs a freshly checked public root.
    detail = (
        "assignment is None or (viewer.detail_hint is not None "
        "and viewer.detail_hint == details.get(assignment) "
        "and not (transmitting and viewer.scope.policy.mode != 'off'))"
    )
    [eligible] = matching_uses(batch.body, detail)
    assert any(
        isinstance(stmt, ast.Assign)
        and stmt.value is eligible
        and ast.unparse(stmt.targets[0]) == "detail_clean"
        for stmt in ast.walk(batch)
    )
    [sending] = matching_uses([ast.Expr(value=eligible)], "transmitting")
    assert isinstance(sending, ast.Name)
    sending.id = "polling"
    assert not matching_uses(batch.body, detail)
    skip = (
        "result[ident] is not None or "
        "(detail_clean and hint is not None and viewer.roster_hint == hint)"
    )
    [guard] = matching_uses(batch.body, skip)
    assert any(
        isinstance(branch, ast.If)
        and branch.test is guard
        and len(branch.body) == 1
        and isinstance(branch.body[0], ast.Continue)
        for branch in ast.walk(batch)
    )
    [known] = matching_uses([ast.Expr(value=guard)], "hint is not None")
    assert isinstance(known, ast.Compare)
    known.ops[0] = ast.Is()
    assert not matching_uses(batch.body, skip)

    # Merely running a new projection cannot authorize a group whose original recipient
    # would now see different authors. The verdict must compare their visibility digests.
    verdict = "None if fresh.visibility_digest == viewer.scope.visibility_digest else RESET"
    [decision] = matching_uses(batch.body, verdict)
    assert isinstance(decision, ast.IfExp)
    decision.orelse = ast.Constant(value=None)
    assert not matching_uses(batch.body, verdict)


def test_only_historical_waits_may_use_historical_authority() -> None:
    wait = source_function(APP, "services.room_timeline_assignments._wait_item")

    def selects_current_audience() -> bool:
        return any(
            isinstance(branch, ast.If)
            and ast.unparse(branch.test) == "event.status == 'pending'"
            and named_calls(branch.body, "require_room_work_audience")
            and not named_calls(branch.body, "resolver")
            and named_calls(branch.orelse, "resolver")
            for branch in ast.walk(wait)
        )

    assert selects_current_audience()
    [classification] = [
        branch
        for branch in ast.walk(wait)
        if isinstance(branch, ast.If) and ast.unparse(branch.test) == "event.status == 'pending'"
    ]
    # Both original resolvers and their row arguments survive. Reversing just their status
    # branches would let a pending decision call the history-only resolver.
    classification.body, classification.orelse = classification.orelse, classification.body
    assert not selects_current_audience()


def test_checked_answer_text_must_still_belong_to_the_current_checkpoint() -> None:
    source = source_function(APP, "services.room_answer_source.read_room_answer_slot")

    def display_paths() -> list[ast.stmt]:
        return [
            stmt
            for stmt in source.body
            if isinstance(stmt, ast.If)
            and ast.unparse(stmt.test) == "slot.kind in ('option', 'options')"
            and named_calls(stmt.body, "check_option_display")
            and named_calls(stmt.orelse, "checked_message_text")
        ]

    def rechecks_after_display() -> bool:
        reads = [i for i, stmt in enumerate(source.body) if named_calls([stmt], "answer_source")]
        displays = [source.body.index(stmt) for stmt in display_paths()]
        checks = [
            i
            for i, stmt in enumerate(source.body)
            if isinstance(stmt, ast.If)
            and ast.unparse(stmt.test) == "current.slot.token != slot.token"
            and any(
                isinstance(reject, ast.Raise)
                and reject.exc is not None
                and ast.unparse(reject.exc) == "stale_answer()"
                for reject in stmt.body
            )
        ]
        [release] = [
            i
            for i, stmt in enumerate(source.body)
            if isinstance(stmt, ast.Return)
            and stmt.value is not None
            and ast.unparse(stmt.value) == "slot"
        ]
        return (
            len(reads) == 2
            and bool(displays)
            and len(checks) == 1
            and reads[0] < min(displays) <= max(displays) < reads[1] < checks[0] < release
        )

    assert rechecks_after_display()
    [_, current] = [stmt for stmt in source.body if named_calls([stmt], "answer_source")]
    [first_label] = display_paths()
    source.body.remove(current)
    source.body.insert(source.body.index(first_label), current)
    assert not rechecks_after_display()


def test_only_the_verified_connection_can_issue_an_attempt_and_answer_token() -> None:
    source = source_function(APP, "services.room_answer_source.answer_source")
    [cell_read] = [
        stmt for stmt in source.body if named_calls([stmt], "room_checkpoint_interrupts")
    ]
    [token] = [stmt for stmt in source.body if named_calls([stmt], "receipt_digests")]
    [gate] = [
        stmt
        for stmt in source.body
        if isinstance(stmt, ast.If) and named_calls(stmt.body, "require_product_connection")
    ]
    assert source.body.index(cell_read) < source.body.index(gate) < source.body.index(token)

    def verifies_connection() -> bool:
        return ast.unparse(gate.test) == "wait.kind == 'connection'" and bool(
            matching_uses(
                gate.body, "require_product_connection(db, context, run, interrupt, policy)"
            )
        )

    assert verifies_connection()
    gate.test = ast.parse("wait.kind == 'question'", mode="eval").body
    assert not verifies_connection()


def test_answer_controls_only_appear_on_the_original_pending_event() -> None:
    wait = source_function(APP, "services.room_timeline_assignments._wait_item")
    [branch] = [
        stmt
        for stmt in wait.body
        if isinstance(stmt, ast.If) and named_calls(stmt.body, "pending_wait_controls")
    ]
    condition = (
        "event.status == 'pending' and "
        "(event.object_version, event.ordinal, event.frame) == (1, 1, 0)"
    )
    expected = ast.dump(ast.parse(condition, mode="eval").body)
    assert ast.dump(branch.test) == expected
    assert (
        ast.unparse(branch.body[0])
        == "controls = await pending_wait_controls(db, actor, scope, target)"
    )
    [card] = named_calls(wait.body, "RoomTimelineItem")
    [answer] = [kw.value for kw in card.keywords if kw.arg == "answer"]
    assert ast.unparse(answer) == "controls.answer"
    assert isinstance(branch.test, ast.BoolOp)
    # The pending status is still valid in this mutation, but a later version of that
    # journal event would also acquire the original input control.
    del branch.test.values[1]
    assert ast.dump(branch.test) != expected


def test_answer_conversion_cannot_suspend_after_the_checkpoint_recheck() -> None:
    project = source_function(APP, "services.room_timeline_answers.pending_wait_controls")
    [read] = named_calls(project.body, "read_room_answer_slot")

    def later_awaits() -> list[str]:
        return [
            ast.unparse(node.value.func)
            for node in ast.walk(project)
            if isinstance(node, ast.Await)
            and isinstance(node.value, ast.Call)
            and node.lineno > read.lineno
        ]

    assert not later_awaits()
    display = source_function(APP, "services.room_timeline_answers._display")
    assert isinstance(display, ast.FunctionDef)
    [release] = [
        stmt
        for stmt in project.body
        if isinstance(stmt, ast.Assign) and named_calls([stmt], "_display")
    ]
    release.value = ast.copy_location(ast.Await(value=release.value), release.value)
    assert later_awaits() == ["_display"]
