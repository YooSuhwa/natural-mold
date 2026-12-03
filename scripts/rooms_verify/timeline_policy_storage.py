"""Inspect an isolated S14 room, including the earliest physical checkpoint and task writes."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

import psycopg
from app.conversation_runs.room_controls import ROOM_CONTROL_VERSION
from app.conversation_runs.site import ROOM_TEXT_CONTROL_JOB
from conversation_gate_verify.db_proof import BY_CONVERSATION, journal_text, text_values
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg import sql
from psycopg.rows import DictRow, dict_row
from pydantic import BaseModel
from timeline_policy_worker import observed
from work_fixture_seed import _isolated_admin

if TYPE_CHECKING:
    from work_fixtures import WorkFixture

_ROOM_TABLES = (
    "room_command_receipts",
    "room_messages",
    "room_message_versions",
    "room_instruction_versions",
    "room_events",
    "room_requests",
    "room_tasks",
    "room_assignments",
    "room_deliveries",
    "room_assignment_runs",
    "room_assignment_results",
    "room_progress_sources",
    "room_file_versions",
    "room_file_objects",
    "room_file_candidates",
    "room_message_files",
    "room_message_file_outputs",
    "room_file_publications",
)
# These counts include unlinked inserts. A rejected command must not create a stray job or run.
_EXECUTION_TABLES = (
    "conversations",
    "conversation_run_inputs",
    "conversation_runs",
    "token_usages",
    "message_attachments",
    "conversation_artifacts",
    "conversation_run_tool_receipts",
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
)
_INPUT_TAG = "E2E_CONVERSATION_GATE"
_HEAD = "Gate stream started."
_TAIL = "Gate stream complete."
_MODEL_LOG = b"E2E conversation gate model invocation"


@contextmanager
def _snapshot(fx: WorkFixture) -> Iterator[psycopg.Connection[DictRow]]:
    admin = _isolated_admin(fx.api_base)
    socket = Path(str(admin.query["host"]))
    with psycopg.Connection[DictRow].connect(
        host=str(socket),
        port=int(str(admin.query["port"])),
        dbname=admin.database,
        user=admin.username,
        row_factory=dict_row,
        connect_timeout=5,
        options="-c statement_timeout=10000",
        application_name="rooms_s14_readonly",
    ) as db:
        db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        db.read_only = True
        path = db.execute("SHOW data_directory").fetchone()
        if not path or Path(path["data_directory"]).resolve() != (socket.parent / "data").resolve():
            raise ValueError("Expected the private native PostgreSQL cluster bound to this fixture")
        yield db


def _counts(fx: WorkFixture) -> dict[str, int]:
    result = {}
    with _snapshot(fx) as db:
        # The timeline gate provisions an entire cluster per scenario.
        for table in (*_ROOM_TABLES, *_EXECUTION_TABLES):
            query = sql.SQL("SELECT count(*) AS n FROM {}").format(sql.Identifier(table))
            result[table] = next(iter(db.execute(query)))["n"]
        result["room_run_jobs"] = next(
            iter(db.execute("SELECT count(*) AS n FROM jobs WHERE type LIKE 'conversation.%'"))
        )["n"]
    logs = Path(os.environ["ROOMS_WORK_OBSERVATIONS"]).parent
    for key, pattern in (
        ("worker_model_calls", "*-worker.log"),
        ("api_model_calls", "replica-*.log"),
    ):
        result[key] = 0
        for path in logs.glob(pattern):
            with path.open("rb") as source:
                result[key] += sum(line.count(_MODEL_LOG) for line in source)
    entries = observed(logs / "observations")
    if not any(e["kind"] == "observer_started" for e in entries):
        raise AssertionError("The physical worker call observer is missing")
    result["worker_model_entries"] = sum(
        e["kind"] in {"model_stream", "model_generate"} for e in entries
    )
    return result


async def durable_counts(fx: WorkFixture) -> dict[str, int]:
    """Compare before/after a denial or retried command after preceding work has settled."""
    return await asyncio.to_thread(_counts, fx)


def _clean(surface: str, value: Any, markers: Sequence[str]) -> None:
    if any(marker in item for item in text_values(value) for marker in markers):
        raise AssertionError(f"An unprotected synthetic marker reached {surface}")


def _room_storage(fx: WorkFixture, markers: Sequence[str]) -> dict[str, int]:
    counts = {}
    with _snapshot(fx) as db:
        for name in _ROOM_TABLES:
            query = sql.SQL("SELECT to_jsonb(t) AS row FROM {} t WHERE room_id=%s").format(
                sql.Identifier(name)
            )
            rows = [v["row"] for v in db.execute(query, (fx.room_id,))]
            _clean(name, rows, markers)
            counts[name] = len(rows)
        # Denial audits may precede the creation of a Room work or a physical conversation ID.
        for name in ("audit_events", "guardrail_events"):
            query = sql.SQL("SELECT to_jsonb(t) AS row FROM {} t WHERE tenant_id=%s").format(
                sql.Identifier(name)
            )
            for row in db.execute(query, (fx.tenant_id,)):
                _clean(name, row, markers)
    return counts


async def verify_room_storage(fx: WorkFixture, *, raw_markers: Sequence[str]) -> dict[str, int]:
    return await asyncio.to_thread(_room_storage, fx, raw_markers)


def _checkpoint_storage(
    db: psycopg.Connection[DictRow],
    thread: str,
    markers: Sequence[str],
    input_masks: Sequence[str],
    output_mask: str,
) -> dict[str, Any]:
    serde = JsonPlusSerializer()
    checkpoints = list(
        db.execute(
            """SELECT checkpoint_id, checkpoint_ns, checkpoint, metadata FROM checkpoints
           WHERE thread_id=%s ORDER BY checkpoint_id""",
            (thread,),
        )
    )
    if not checkpoints:
        raise AssertionError("Worker produced no physical checkpoints")
    # Resolve immutable versions exactly as the Postgres saver does. Also scan unreferenced
    # blobs, which would otherwise be invisible in a read through the LangGraph state API.
    blobs = {}
    for r in db.execute(
        "SELECT checkpoint_ns, channel, version, type, blob "
        "FROM checkpoint_blobs WHERE thread_id=%s",
        (thread,),
    ):
        if r["type"] == "empty" and r["blob"] is None:
            continue
        raw = bytes(r["blob"])
        value = serde.loads_typed((r["type"], raw))
        _clean("checkpoint_blobs", [raw, value], markers)
        blobs[r["checkpoint_ns"], r["channel"], r["version"]] = value
    writes: dict[str, list[Any]] = {}
    ids = {row["checkpoint_id"] for row in checkpoints}
    for r in db.execute(
        """SELECT checkpoint_id, type, blob FROM checkpoint_writes WHERE thread_id=%s
           ORDER BY checkpoint_id, task_id, idx""",
        (thread,),
    ):
        if r["checkpoint_id"] not in ids:
            raise AssertionError("A task write has no parent checkpoint")
        raw = bytes(r["blob"])
        value = serde.loads_typed((r["type"], raw))
        _clean("checkpoint_writes", [raw, value], markers)
        writes.setdefault(r["checkpoint_id"], []).append(value)

    first: dict[str, int] = {}
    locations: set[str] = set()
    for index, record in enumerate(checkpoints):
        cp = record["checkpoint"]
        _clean("checkpoint row", record, markers)
        values = list(cp.get("channel_values", {}).values())
        for channel, version in cp["channel_versions"].items():
            key = (record["checkpoint_ns"], channel, str(version))
            if key in blobs:
                values.append(blobs[key])
        for source, data in (
            ("snapshot", values),
            ("pending_write", writes.get(record["checkpoint_id"], [])),
        ):
            for piece in text_values(data):
                if _INPUT_TAG in piece:
                    if not all(mask in piece for mask in input_masks):
                        raise AssertionError("The earliest human input lost its protected text")
                    first.setdefault("input", index)
                    locations.add(source + "_input")
                if _HEAD in piece:
                    if output_mask not in piece or _TAIL not in piece:
                        raise AssertionError(
                            "A partial or uninspected assistant answer was checkpointed"
                        )
                    first.setdefault("output", index)
                    locations.add(source + "_output")
    if set(first) != {"input", "output"} or not writes or "pending_write_output" not in locations:
        raise AssertionError(f"Missing physical model state or task writes: {sorted(locations)}")
    return {
        "checkpoint_rows": len(checkpoints),
        "decoded_blobs": len(blobs),
        "decoded_pending_writes": sum(map(len, writes.values())),
        "first_protected_input_checkpoint_index": first["input"],
        "first_protected_output_checkpoint_index": first["output"],
        "positive_storage_surfaces": sorted(locations),
        "raw_marker_hits": 0,
    }


def _single_run(fx: WorkFixture, message_id: UUID) -> DictRow | None:
    with _snapshot(fx) as db:
        rows = list(
            db.execute(
                """SELECT link.conversation_id, link.run_id, a.status AS assignment,
                      r.status AS run, r.error_code, r.worker_instance_id,
                      j.state, j.attempts, j.type, z.id AS result
               FROM room_requests q JOIN room_assignments a ON a.request_id=q.id
               LEFT JOIN room_assignment_runs link ON link.assignment_id=a.id
               LEFT JOIN room_assignment_results z ON z.run_id=link.run_id
               LEFT JOIN conversation_runs r ON r.id=link.run_id
               LEFT JOIN jobs j ON j.resource_id=r.id::text AND starts_with(j.type, 'conversation.')
               WHERE q.room_id=%s AND q.message_id=%s""",
                (fx.room_id, message_id),
            )
        )
    if not rows:
        return None
    if len(rows) != 1:
        raise AssertionError("The single-target command created more than one execution")
    return rows[0]


def _finished(fx: WorkFixture, message_id: UUID) -> tuple[UUID, UUID] | None:
    row = _single_run(fx, message_id)
    if row is None:
        return None
    if row["assignment"] in {"failed", "canceled", "rejected"} or row["run"] in {
        "failed",
        "stale",
        "canceled",
    }:
        raise AssertionError(f"Worker failed, assignment={row['assignment']} run={row['run']}")
    if (row["assignment"], row["run"], row["state"]) != ("completed", "completed", "succeeded"):
        return None
    if (
        not row["worker_instance_id"]
        or row["attempts"] != 1
        or row["type"] != ROOM_TEXT_CONTROL_JOB
    ):
        raise AssertionError("The protected run did not finish once on its real Room worker")
    if not row["result"]:
        return None
    return row["conversation_id"], row["run_id"]


def _registered_text_source(
    db: psycopg.Connection[DictRow], fx: WorkFixture, run: UUID, observations: list[dict[str, Any]]
) -> None:
    # The graph task registry and the jobs heartbeat use different instance IDs. Bind
    # the heartbeat to the process that actually yielded this run's fixture output.
    pids = {r["pid"] for r in observations if r["kind"] == "model_fragment"}
    if len(pids) != 1:
        raise AssertionError("Expected one physical worker process for the inspected run")
    workers = db.execute(
        "SELECT job_types FROM job_workers WHERE worker_id LIKE %s",
        (f"%-{pids.pop()}-%",),
    ).fetchall()
    if len(workers) != 1 or ROOM_TEXT_CONTROL_JOB not in workers[0]["job_types"]:
        raise AssertionError("The executing worker did not register its Room v5 capability")
    source = db.execute(
        """SELECT j.type, j.payload, link.input_id, c.source,
                  r.metadata_json -> 'room_control_version' AS control_version,
                  i.admission_policy_snapshot ->> 'surface' AS surface,
                  r.metadata_json -> 'conversation_gate_admission' AS run_pin,
                  i.admission_policy_snapshot AS input_pin
           FROM room_assignment_runs link
           JOIN conversations c ON c.id = link.conversation_id
           JOIN conversation_runs r ON r.id=link.run_id AND r.conversation_id=c.id
           JOIN conversation_run_inputs i ON i.id=link.input_id AND i.run_id=r.id
           JOIN jobs j ON j.resource_id=r.id::text AND j.idempotency_key=r.id::text
           WHERE link.room_id=%s AND link.run_id=%s AND j.type=%s""",
        (fx.room_id, run, ROOM_TEXT_CONTROL_JOB),
    ).fetchall()
    if len(source) != 1:
        raise AssertionError("Missing unique Room v5 job for the observed physical run")
    row = source[0]
    if (
        row["payload"] != {"run_id": str(run), "input_id": str(row["input_id"])}
        or row["source"] != "room"
        or row["surface"] != "room_text"
        or type(row["control_version"]) is not int
        or row["control_version"] != ROOM_CONTROL_VERSION
        or row["run_pin"] != row["input_pin"]
    ):
        raise AssertionError("A Room v5 job lost its admitted source or typed control version")


def _strict_progress(db: psycopg.Connection[DictRow], fx: WorkFixture, run: UUID) -> dict[str, int]:
    # A complete-hold answer can become a final result, but even its last native
    # frame is ineligible as an intermediate progress source.
    sources = db.execute(
        "SELECT progress_id FROM room_progress_sources WHERE run_id=%s", (run,)
    ).fetchall()
    if sources:
        raise AssertionError("A strict physical run registered a progressive Room source")
    progress_events = db.execute(
        """SELECT e.seq FROM room_events e
           JOIN room_assignment_runs link ON link.room_id=e.room_id
                 AND link.assignment_id=e.assignment_id
           WHERE link.run_id=%s AND (e.origin_kind='progress' OR e.kind='progress.updated')""",
        (run,),
    ).fetchall()
    if progress_events:
        raise AssertionError("A strict assignment acquired a progressive Room journal event")
    public_events = db.execute(
        """SELECT to_jsonb(e) AS value FROM room_events e
           WHERE e.room_id=%s AND e.audience='room'""",
        (fx.room_id,),
    ).fetchall()
    if any(
        row["value"]["origin_kind"] == "progress" or row["value"]["kind"] == "progress.updated"
        for row in public_events
    ):
        raise AssertionError("Requester progress entered the public Room journal")
    # A leaked identifier in a public post or ordinary status update remains a
    # disclosure even if the writer labelled the event as an unrelated kind.
    private_ids = db.execute(
        """SELECT DISTINCT p.progress_id FROM room_progress_sources p
           JOIN room_assignment_runs link ON link.run_id=p.run_id WHERE link.room_id=%s""",
        (fx.room_id,),
    ).fetchall()
    forbidden = [
        token for row in private_ids for token in (str(row["progress_id"]), row["progress_id"].hex)
    ]
    if forbidden:
        _clean("a public Room status row", public_events, forbidden)
        for table in ("room_messages", "room_message_versions"):
            query = sql.SQL("SELECT to_jsonb(t) AS value FROM {} t WHERE room_id=%s").format(
                sql.Identifier(table)
            )
            for row in db.execute(query, (fx.room_id,)):
                _clean(table, row, forbidden)
    return {
        "strict_progress_source_rows": 0,
        "strict_progress_events": 0,
        "public_progress_events": 0,
        "private_progress_ids_checked": len(private_ids),
        "private_progress_id_references_on_public_rows": 0,
    }


def _physical(
    fx: WorkFixture,
    ids: tuple[UUID, UUID],
    markers: Sequence[str],
    input_masks: Sequence[str],
    output_mask: str,
) -> dict[str, Any]:
    thread = str(ids[0])
    observations = [
        v for v in observed(Path(os.environ["ROOMS_WORK_OBSERVATIONS"])) if v["run"] == str(ids[1])
    ]
    fragments = [v for v in observations if v["kind"] == "model_fragment"]
    if [v["count"] for v in fragments] != list(range(6)):
        raise AssertionError(
            "The physical model did not emit its three-part email and full six-part response"
        )
    bodies = [v for v in observations if v["kind"] == "native_body"]
    if not bodies or min(v["time_ns"] for v in bodies) < fragments[-1]["time_ns"]:
        raise AssertionError(
            "Missing protected body or a native content frame was sent before the final model chunk"
        )
    with _snapshot(fx) as db:
        _registered_text_source(db, fx, ids[1], observations)
        proof = _checkpoint_storage(db, thread, markers, input_masks, output_mask)
        result = db.execute(
            "SELECT body, detector_version FROM room_assignment_results "
            "WHERE room_id=%s AND run_id=%s",
            (fx.room_id, ids[1]),
        ).fetchone()
        if not result or not all(s in result["body"] for s in (_HEAD, output_mask, _TAIL)):
            raise AssertionError("Missing complete, redacted physical Room result")
        if "schift-v7-9d9bc145" not in result["detector_version"]:
            raise AssertionError("Room output lacks a pinned Schift receipt")
        _clean("room_assignment_results", result, markers)
        proof.update(_strict_progress(db, fx, ids[1]))
        proof.update(
            job_type=ROOM_TEXT_CONTROL_JOB,
            worker_registered_for_job=True,
            admitted_room_source_verified=True,
            protected_room_result=True,
            model_text_fragments=len(fragments),
            email_split_across_model_chunks=3,
            native_body_frames=len(bodies),
            native_body_frames_before_full_answer=0,
        )
        for name, where in BY_CONVERSATION.items():
            query = sql.SQL("SELECT to_jsonb(t) AS row FROM {} t WHERE {}").format(
                sql.Identifier(name),
                sql.SQL(where),
            )
            rows = [r["row"] for r in db.execute(query, (thread,) * where.count("%s"))]
            _clean(name, rows, markers)
            if name == "conversation_run_inputs":
                if len(rows) != 1 or rows[0]["admission_inspection_status"] != "complete":
                    raise AssertionError("Expected one fully inspected physical input")
                detector = rows[0]["admission_detector_version"] or ""
                if "schift-v7-9d9bc145" not in detector or not all(
                    any(mask in value for value in text_values(rows[0]["input_payload"]))
                    for mask in input_masks
                ):
                    raise AssertionError("Missing redacted queue input or pinned Schift receipt")
                proof["input_detector"] = detector
            if name == "token_usages":
                if (
                    len(rows) != 1
                    or rows[0]["run_id"] != str(ids[1])
                    or rows[0]["room_id"] != str(fx.room_id)
                ):
                    raise AssertionError("Expected one usage row belonging to this Room run")
                if (rows[0]["prompt_tokens"], rows[0]["completion_tokens"]) != (30, 12):
                    raise AssertionError("Unexpected usage from the scripted physical worker")
                proof["metered_calls"] = 1
            if name in {"message_events", "message_event_chunks", "conversation_history_events"}:
                joined = list(journal_text(rows))
                _clean(name + ".joined", joined, markers)
                if name == "message_event_chunks":
                    if not any(_HEAD in s and _TAIL in s and output_mask in s for s in joined):
                        raise AssertionError(
                            "Missing complete protected answer in durable native journal"
                        )
                    proof["durable_event_chunks"] = len(rows)
        return proof


async def verify_worker_storage(
    fx: WorkFixture,
    message_id: UUID,
    *,
    raw_markers: Sequence[str],
    input_masks: Sequence[str],
    output_mask: str = "[이메일]",
) -> dict[str, Any]:
    """Wait for exactly one real Room worker, then inspect its queue, journal and all writes."""
    async with asyncio.timeout(180):
        while True:
            ids = await asyncio.to_thread(_finished, fx, message_id)
            if ids:
                break
            await asyncio.sleep(0.3)
    return await asyncio.to_thread(_physical, fx, ids, raw_markers, input_masks, output_mask)


def _has_tool_arguments(value: object) -> bool:
    if isinstance(value, BaseModel):
        return _has_tool_arguments(value.model_dump())
    if isinstance(value, Mapping):
        return value.get("expression") == "오늘" or any(
            _has_tool_arguments(v) for v in value.values()
        )
    if isinstance(value, (list, tuple)):
        return any(_has_tool_arguments(v) for v in value)
    if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            return _has_tool_arguments(json.loads(value))
        except ValueError:
            return False
    return False


def _tool_denial(fx: WorkFixture, row: DictRow) -> dict[str, Any]:
    from app.conversation_gate.decisions import GateReason

    thread = str(row["conversation_id"])
    run = str(row["run_id"])
    witness = observed(Path(os.environ["ROOMS_WORK_OBSERVATIONS"]))
    proposed = [w for w in witness if w["kind"] == "model_proposals" and w["run"] == run]
    if [w["count"] for w in proposed] != [4]:
        raise AssertionError("The worker did not produce the four expected tool proposals")
    if any(w["kind"] in {"tool_node", "datetime_started", "relative_started"} for w in witness):
        raise AssertionError("A ToolNode or a proposed builtin entered execution")
    markers = ("call_e2e_tool_group_",)
    n_writes = 0
    serde = JsonPlusSerializer()
    with _snapshot(fx) as db:
        receipts = db.execute(
            "SELECT count(*) AS n FROM conversation_run_tool_receipts WHERE run_id=%s", (run,)
        ).fetchone()
        if not receipts or receipts["n"]:
            raise AssertionError("An unsupported model tool acquired an execution receipt")
        rejection = row["error_code"] == GateReason.UNSUPPORTED_FIELD.value
        for table in ("checkpoints", "message_event_chunks", "message_events"):
            column = "thread_id" if table == "checkpoints" else "conversation_id"
            q = sql.SQL("SELECT to_jsonb(t) AS row FROM {} t WHERE {}=%s").format(
                sql.Identifier(table), sql.Identifier(column)
            )
            for item in db.execute(q, (thread,)):
                _clean(table, item, markers)
                if _has_tool_arguments(item):
                    raise AssertionError("Unsupported tool arguments reached the durable journal")
                if any(GateReason.UNSUPPORTED_FIELD.value in s for s in text_values(item)):
                    rejection = True
        for table in ("checkpoint_blobs", "checkpoint_writes"):
            q = sql.SQL("SELECT type, blob FROM {} WHERE thread_id=%s AND blob IS NOT NULL").format(
                sql.Identifier(table)
            )
            for item in db.execute(q, (thread,)):
                value = serde.loads_typed((item["type"], bytes(item["blob"])))
                _clean(table, [item["blob"], value], markers)
                if _has_tool_arguments(value):
                    raise AssertionError("Unsupported tool arguments reached a checkpoint")
                n_writes += 1
        results = db.execute(
            "SELECT count(*) AS n FROM room_assignment_results WHERE run_id=%s", (run,)
        ).fetchone()
        if not results or results["n"]:
            raise AssertionError("An unsupported tool response published a Room result")
        if not rejection:
            raise AssertionError(
                f"Run lacked the expected unsupported-field error, code={row['error_code']}"
            )
    if not n_writes:
        raise AssertionError("The worker's rejected turn had no checkpoint state to inspect")
    return {
        "generated_tool_proposals": 4,
        "worker_tool_entries": 0,
        "tool_receipts": 0,
        "checkpoint_payloads_inspected": n_writes,
        "persisted_tool_calls": 0,
        "worker_error": GateReason.UNSUPPORTED_FIELD.value,
    }


async def verify_blocked_tools(fx: WorkFixture, message_id: UUID) -> dict[str, Any]:
    """Wait for the actual model to propose a fixture tool, and prove the call did not execute."""
    async with asyncio.timeout(180):
        while True:
            row = await asyncio.to_thread(_single_run, fx, message_id)
            if row and row["run"] in {"completed", "canceled", "stale", "failed"}:
                if (
                    row["run"] != "failed"
                    or not row["worker_instance_id"]
                    or row["type"] != ROOM_TEXT_CONTROL_JOB
                ):
                    raise AssertionError(
                        "Expected one failed worker run on the protected Room path"
                    )
                if row["state"] in {"failed", "succeeded"}:
                    break
            await asyncio.sleep(0.3)
    return await asyncio.to_thread(_tool_denial, fx, row)
