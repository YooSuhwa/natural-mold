"""Inspect one verify-moldy conversation without exporting its payloads or DB credentials."""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any, Final, LiteralString
from uuid import UUID

import psycopg
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg import sql
from psycopg.rows import DictRow, dict_row
from pydantic import BaseModel

RUN_IDS: Final = "SELECT id FROM conversation_runs WHERE conversation_id = %s"
TEXT_RUN_IDS: Final = "SELECT id::text FROM conversation_runs WHERE conversation_id = %s"

BY_CONVERSATION: dict[str, LiteralString] = {
    "conversations": "id = %s",
    "conversation_run_inputs": "conversation_id = %s",
    "ag_ui_command_receipts": "conversation_id = %s",
    "conversation_runs": "conversation_id = %s",
    "message_events": "conversation_id = %s",
    "message_event_chunks": "conversation_id = %s",
    "guardrail_events": "conversation_id = %s",
    "conversation_history_manifests": "conversation_id = %s",
    "conversation_history_checkpoints": "conversation_id = %s",
    "conversation_history_events": "conversation_id = %s",
    "conversation_run_metrics": f"run_id IN ({RUN_IDS})",
    "jobs": f"resource_id IN ({TEXT_RUN_IDS})",
    "token_usages": f"conversation_id = %s OR run_id IN ({RUN_IDS})",
    "audit_events": f"target_id = %s OR run_id IN ({TEXT_RUN_IDS})",
    "checkpoints": "thread_id = %s",
}


def text_values(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (bytes, bytearray, memoryview)):
        yield bytes(value).decode(errors="replace")
    elif isinstance(value, Mapping):
        content = value.get("content")
        if isinstance(content, list):
            # LangChain messages can deliver one visible word across consecutive text blocks.
            parts = (
                part if isinstance(part, str) else part.get("text")
                for part in content
                if isinstance(part, str | Mapping)
            )
            yield "".join(part for part in parts if isinstance(part, str))
        for key, item in value.items():
            yield from text_values(key)
            yield from text_values(item)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from text_values(item)
    elif isinstance(value, BaseModel):
        yield from text_values(value.model_dump())
    elif is_dataclass(value) and not isinstance(value, type):
        yield from text_values(asdict(value))
    elif value is not None:
        # LangGraph's slots-based Send and snapshot wrappers can carry messages.
        yield repr(value)


def journal_text(rows: list[dict[str, Any]]) -> Iterator[str]:
    """Reassemble adjacent native and public body deltas in journal order."""
    bodies: dict[tuple[str, str], list[str]] = defaultdict(list)
    for row in sorted(rows, key=lambda e: e.get("seq_start", e.get("sequence_start", 0))):
        for event in row.get("events") or []:
            if not isinstance(event, Mapping):
                continue
            data = event.get("data")
            message_id = str(row.get("assistant_msg_id", row.get("assistant_message_id", "")))
            if event.get("type") == "TEXT_MESSAGE_CONTENT" and isinstance(event.get("delta"), str):
                bodies[(message_id, str(event.get("messageId", "")))].append(event["delta"])
            if not isinstance(data, Mapping) or data.get("event") != "content-block-delta":
                continue
            delta = data.get("delta")
            if isinstance(delta, Mapping) and isinstance(delta.get("text"), str):
                bodies[(message_id, str(data.get("message_id", "")))].append(delta["text"])
    for parts in bodies.values():
        yield "".join(parts)


def inspect(spec: dict[str, Any]) -> dict[str, Any]:
    conversation = str(UUID(spec["conversationId"]))
    run_dir = Path(spec["runDir"]).resolve(strict=True)
    pg_dir = Path(spec["pgData"]).resolve(strict=True)
    if pg_dir != run_dir / "pg":
        raise ValueError("Expected a verify-moldy cluster")
    markers = spec["markers"]
    if not isinstance(markers, list) or not all(isinstance(m, str) and m for m in markers):
        raise ValueError("Invalid markers")

    counts: dict[str, int] = {}
    hits: dict[str, list[int]] = {}
    columns: dict[str, list[dict[str, Any]]] = {}

    def scan(table: str, values: Iterator[str]) -> None:
        found = set()
        for value in values:
            found.update(i for i, marker in enumerate(markers) if marker in value)
        if found:
            hits[table] = sorted(found)

    serde = JsonPlusSerializer()
    decoded = {}
    with psycopg.Connection[DictRow].connect(
        host="127.0.0.1",
        port=int(spec["port"]),
        dbname=spec["database"],
        user=spec["user"],
        password=spec["password"],
        row_factory=dict_row,
    ) as db:
        db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        db.read_only = True
        actual = db.execute("SHOW data_directory").fetchone()
        if not actual or Path(actual["data_directory"]).resolve() != pg_dir:
            raise ValueError("Database is not the target verify-moldy cluster")
        for name, where in BY_CONVERSATION.items():
            query = sql.SQL("SELECT to_jsonb(t) AS row FROM {} t WHERE {}").format(
                sql.Identifier(name), sql.SQL(where)
            )
            rows = [r["row"] for r in db.execute(query, (conversation,) * where.count("%s"))]
            columns[name] = rows
            counts[name] = len(rows)
            scan(name, text_values(rows))
            if name in (
                "message_events",
                "message_event_chunks",
                "conversation_history_events",
            ):
                scan(name + ".joined", journal_text(rows))
        for name in ("checkpoint_blobs", "checkpoint_writes"):
            query = sql.SQL("SELECT channel, type, blob FROM {} WHERE thread_id = %s").format(
                sql.Identifier(name)
            )
            records = list(db.execute(query, (conversation,)))
            counts[name] = len(records)
            values = []
            for record in records:
                blob = record["blob"]
                if record["type"] == "empty" and blob is None:
                    continue
                payload = bytes(blob)
                values.append(payload)
                values.append(serde.loads_typed((record["type"], payload)))
            decoded[name] = len(values) // 2
            scan(name, text_values(values))
        orphans = next(
            db.execute(
                "SELECT count(*) AS n FROM checkpoint_writes w "
                "LEFT JOIN checkpoints c USING (thread_id, checkpoint_ns, checkpoint_id) "
                "WHERE w.thread_id = %s AND c.checkpoint_id IS NULL",
                (conversation,),
            )
        )
        counts["orphan_checkpoint_writes"] = orphans["n"]
    counts.update(
        inputs=counts["conversation_run_inputs"],
        runs=counts["conversation_runs"],
        receipts=counts["ag_ui_command_receipts"],
        jobs=counts["jobs"],
        calls=counts["token_usages"],
    )
    counts["native_tool_starts"] = len(
        {
            (event["run_id"], data["tool_call_id"])
            for row in columns["message_event_chunks"]
            for event in row.get("events") or []
            if isinstance(event, Mapping)
            and isinstance(data := event.get("data"), Mapping)
            and data.get("event") == "tool-started"
            and data.get("tool_call_id")
            and event.get("run_id")
        }
    )
    return {
        "counts": counts,
        "hits": hits,
        "decoded": decoded,
        "decisions": [
            {"reason": r["reason_code"], "outcome": r["outcome"]}
            for r in columns["audit_events"]
            if r["action"] == "conversation_gate.decision"
        ],
        "inputs": [
            {
                "id": r["id"],
                "runId": r["run_id"],
                "status": r["status"],
                "inspection": r["admission_inspection_status"],
                "policyVersion": r["admission_policy_version"],
                "detectorVersion": r["admission_detector_version"],
            }
            for r in columns["conversation_run_inputs"]
        ],
        "receipts": [
            {
                "publicRunId": r["public_run_id"],
                "inputId": r["input_id"],
                "runId": r["run_id"],
                "digestVersion": r["request_digest_version"],
                "digest": r["request_digest"],
            }
            for r in columns["ag_ui_command_receipts"]
        ],
        "runs": [
            {"id": r["id"], "status": r["status"], "worker": r["worker_instance_id"]}
            for r in columns["conversation_runs"]
        ],
        "jobs": [
            {
                "type": r["type"],
                "state": r["state"],
                "attempts": r["attempts"],
                "runId": r["resource_id"],
            }
            for r in columns["jobs"]
        ],
        "metrics": [
            {
                "promptTokens": r["prompt_tokens"],
                "completionTokens": r["completion_tokens"],
                "ttftMs": r["ttft_ms"],
                "elapsedMs": r["elapsed_ms"],
                "generationMs": r["generation_ms"],
                "usageComplete": r["usage_complete"],
            }
            for r in columns["conversation_run_metrics"]
        ],
    }


if __name__ == "__main__":
    print(json.dumps(inspect(json.load(sys.stdin))))
