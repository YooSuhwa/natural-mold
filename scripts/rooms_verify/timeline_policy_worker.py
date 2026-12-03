"""Observe tool proposals and execution in an actual, disposable S14 jobs worker."""

# ruff: noqa: SLF001 -- observe the original Python code objects; leave execution unchanged.
from __future__ import annotations

import json
import os
import runpy
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import CodeType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from work_processes import WorkProcesses


async def start_policy_worker(worker: WorkProcesses) -> None:
    await worker._start(
        "worker", ["timeline_policy_worker", "--types", ",".join(worker.job_types)]
    )


def observed(directory: Path) -> list[dict[str, Any]]:
    file = directory / "policy-worker.jsonl"
    return (
        [json.loads(line) for line in file.read_bytes().splitlines()]
        if file.exists()
        else []
    )


def _tool_coroutine_code(tool: object) -> CodeType:
    code = getattr(getattr(tool, "coroutine", None), "__code__", None)
    if not isinstance(code, CodeType):
        raise TypeError("The observed date tool must have a Python coroutine")
    return code


@contextmanager
def observe(directory: Path) -> Iterator[None]:
    from app.agent_runtime import e2e_scripted_model as model
    from app.agent_runtime import tool_factory
    from app.agent_runtime.langgraph_event_delivery import ProtocolEventDelivery
    from app.conversation_runs import site
    from langgraph.prebuilt import ToolNode
    from timeline_followup_observer import record_followup_input
    from timeline_instruction_observer import model_instructions
    from timeline_retry_observer import record_retry_input

    if not directory.is_absolute() or directory.stat().st_mode & 0o077:
        raise ValueError("S14 requires a private observations directory")
    started_codes = {
        model.E2EScriptedChatModel._stream.__code__: "model_stream",
        model.E2EScriptedChatModel._generate.__code__: "model_generate",
        ToolNode._run_one.__code__: "tool_node",
        ToolNode._arun_one.__code__: "tool_node",
        _tool_coroutine_code(tool_factory._build_current_datetime_tool()): "datetime_started",
        _tool_coroutine_code(tool_factory._build_resolve_relative_date_tool()): "relative_started",
    }
    proposed = model._tool_group_tool_calls.__code__
    model_stream = model.E2EScriptedChatModel._stream.__code__
    native_delivery = ProtocolEventDelivery._emit_wire.__code__
    monitoring = sys.monitoring
    slot = next(i for i in (4, 3, 1) if monitoring.get_tool(i) is None)
    file = directory / "policy-worker.jsonl"
    fd = os.open(file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)

    def record(kind: str, n: int = 1) -> None:
        lease = site._lease_loss.get()
        row = {
            "pid": os.getpid(),
            "run": str(lease[0]) if lease else None,
            "kind": kind,
            "count": n,
            "time_ns": time.monotonic_ns(),
        }
        os.write(fd, (json.dumps(row) + "\n").encode("ascii"))

    def enter(code: CodeType, _offset: int) -> None:
        if code is native_delivery:
            event = sys._getframe(1).f_locals["wire_event"]
            data = event["data"]
            if event["method"] == "messages" and isinstance(data, dict):
                delta = data.get("delta")
                body = (
                    delta.get("text")
                    if data.get("event") == "content-block-delta"
                    and isinstance(delta, dict)
                    else data.get("content")
                    if data.get("type") == "ai"
                    else None
                )
                if body:
                    record("native_body")
        else:
            kind = started_codes[code]
            record(kind)
            if kind in {"model_stream", "model_generate"}:
                messages = sys._getframe(1).f_locals["messages"]
                text = model.E2EScriptedChatModel._latest_human_text(
                    sys._getframe(1).f_locals["self"], messages
                )
                for marker, name in (
                    (model.VISUAL_SLOW_STREAM_MARKER, "edit"),
                    (model.ROOM_LITERAL_MENTION_MARKER, "short"),
                ):
                    barrier = directory / f"hold-browser-{name}"
                    if marker not in text or not barrier.exists():
                        continue
                    (directory / f"browser-{name}-entered").touch(mode=0o600)
                    record(f"browser_{name}_model_held")
                    deadline = time.monotonic() + 120
                    while barrier.exists():
                        if time.monotonic() >= deadline:
                            raise TimeoutError("Browser did not release the observed provider call")
                        time.sleep(0.05)
                model_instructions(directory, messages, record)
                record_retry_input(directory, messages, record)
                record_followup_input(messages, record)

    def yielded(_code: CodeType, _offset: int, value: object) -> None:
        # Match only this fixture's literal wire fragments. Saving ordinals preserves
        # timing and scope without placing any of the simulated personal data in the proof.
        text = getattr(getattr(value, "message", None), "content", None)
        if isinstance(text, str) and text in model.CONVERSATION_GATE_PARTS:
            record("model_fragment", model.CONVERSATION_GATE_PARTS.index(text))

    def leave(_code: CodeType, _offset: int, value: object) -> None:
        # Count returned proposals. The exact fixed IDs prove this was the synthetic model
        # response. Do not persist any name, arguments, prompt, result, or application secrets.
        expected = {
            "call_e2e_tool_group_dt_0",
            "call_e2e_tool_group_dt_1",
            "call_e2e_tool_group_dt_2",
            "call_e2e_tool_group_relative",
        }
        if isinstance(value, list) and {entry.get("id") for entry in value} == expected:
            record("model_proposals", len(value))

    try:
        monitoring.use_tool_id(slot, "rooms-s14-worker")
        try:
            monitoring.register_callback(slot, monitoring.events.PY_START, enter)
            monitoring.register_callback(slot, monitoring.events.PY_RETURN, leave)
            monitoring.register_callback(slot, monitoring.events.PY_YIELD, yielded)
            for code in started_codes:
                monitoring.set_local_events(slot, code, monitoring.events.PY_START)
            monitoring.set_local_events(
                slot,
                model_stream,
                monitoring.events.PY_START | monitoring.events.PY_YIELD,
            )
            monitoring.set_local_events(
                slot, native_delivery, monitoring.events.PY_START
            )
            monitoring.set_local_events(slot, proposed, monitoring.events.PY_RETURN)
            record("observer_started")
            yield
        finally:
            for code in (*started_codes, native_delivery, proposed):
                monitoring.set_local_events(slot, code, 0)
            monitoring.register_callback(slot, monitoring.events.PY_START, None)
            monitoring.register_callback(slot, monitoring.events.PY_RETURN, None)
            monitoring.register_callback(slot, monitoring.events.PY_YIELD, None)
            monitoring.free_tool_id(slot)
    finally:
        os.close(fd)


if __name__ == "__main__":
    if (
        os.environ.get("MOLDY_DISABLE_ENV_FILE") != "true"
        or os.environ.get("E2E_SCRIPTED_MODEL_ENABLED") != "true"
        or os.environ.get("E2E_LANE") != "scripted"
        or os.environ.get("AUTHZ_MODE") != "enforce"
        or os.environ.get("ROOMS_FIXTURE_ADMIN_URL")
    ):
        raise SystemExit(
            "S14 worker requires the ordinary role in an isolated scripted lane"
        )
    directory = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
    with observe(directory):
        runpy.run_module("app.jobs.worker", run_name="__main__", alter_sys=True)
