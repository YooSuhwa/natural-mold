"""Pause a real Rooms worker between calls and record the effects of permission changes."""

# ruff: noqa: S101 -- these assertions are the acceptance criteria.

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import CodeType
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

if TYPE_CHECKING:
    from work_fixtures import WorkFixture
    from work_processes import WorkProcesses

MARKER = re.compile(r"\bE2E_TOOL_GROUP_ROOMS_AUTH_(CONTROL|TOOL|MEMBER|MODEL)_([0-9A-F]{32})\b")
TOOLS = {"get_current_datetime": 3, "resolve_relative_date": 1}


@contextmanager
def observe_turnover(observations: Path) -> Iterator[None]:
    """Observe existing code bodies in the isolated worker without changing their return values."""
    from langchain_core.messages import SystemMessage
    from langgraph.config import get_config

    from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel
    from app.agent_runtime.tool_factory import (
        _build_current_datetime_tool,
        _build_resolve_relative_date_tool,
    )
    from app.authz.room_execution_scope import recheck_room_execution

    if not (
        os.environ.get("E2E_SCRIPTED_MODEL_ENABLED") == "true"
        and os.environ.get("MOLDY_DISABLE_ENV_FILE") == "true"
        and os.environ.get("APP_ENV", "dev") == "dev"
    ):
        raise ValueError("Turnover observations require the isolated scripted worker")

    model = E2EScriptedChatModel._generate.__code__  # noqa: SLF001 -- real provider entry
    stream = E2EScriptedChatModel._stream.__code__  # noqa: SLF001 -- streaming provider entry
    tools = {
        code: code.co_name
        for builder in (_build_current_datetime_tool, _build_resolve_relative_date_tool)
        for code in builder.__code__.co_consts
        if isinstance(code, CodeType) and code.co_name in TOOLS
    }
    if set(tools.values()) != set(TOOLS):
        raise RuntimeError("Temporal builtin code objects no longer match their fixtures")

    def graph_thread() -> str | None:
        try:
            thread = get_config().get("configurable", {}).get("thread_id")
        except RuntimeError:
            return None
        return str(thread) if thread else None

    cases: dict[str, tuple[str, str]] = {}
    tool_returns: Counter[str] = Counter()
    guard = recheck_room_execution.__code__
    events = sys.monitoring.events
    monitoring = sys.monitoring
    slot = next(i for i in (4, 3, 0, 1) if monitoring.get_tool(i) is None)

    def record(thread: str, event: str, **observed: object) -> None:
        _, sample = cases[thread]
        row = {"event": event, "thread": thread, "pid": os.getpid(), **observed}
        with (observations / f"{sample}.jsonl").open("a", encoding="ascii") as output:
            output.write(json.dumps(row, ensure_ascii=True) + "\n")

    def barrier(thread: str) -> None:
        _, sample = cases[thread]
        flag = observations / f"{sample}.release"
        record(thread, "barrier")
        deadline = time.monotonic() + 60
        while not flag.exists():
            if time.monotonic() >= deadline:
                raise TimeoutError("Isolated permission change did not release the worker")
            time.sleep(0.02)
        record(thread, "release")

    def enter(code: CodeType, _offset: int) -> None:
        frame = sys._getframe(1)  # noqa: SLF001 -- frame observed by CPython
        thread = graph_thread()
        if code in {model, stream}:
            match = next(
                (
                    m
                    for message in frame.f_locals["messages"]
                    if isinstance(message, SystemMessage)
                    if (m := MARKER.search(str(message.content)))
                ),
                None,
            )
            if not match:
                return
            if not thread:
                raise RuntimeError("Scripted provider lost its graph thread identity")
            cases[thread] = (match[1].lower(), match[2].lower())
            record(thread, "provider" if code is model else "provider_stream")
        elif thread in cases and code in tools:
            record(thread, "tool", name=tools[code])

    def returned(code: CodeType, _offset: int, value: Any) -> None:
        thread = graph_thread()
        if thread not in cases:
            return
        mode, _sample = cases[thread]
        if code is model:
            names = [call["name"] for call in value.generations[0].message.tool_calls]
            if names:
                record(thread, "tool_requests", names=names)
                if mode in {"tool", "member"}:
                    barrier(thread)
        elif code in tools:
            # Check that the underlying builtins actually produced their temporal JSON.
            data = json.loads(value)
            if not isinstance(data, dict) or not data:
                raise AssertionError("Temporal builtin returned no result")
            tool_returns[thread] += 1
            record(thread, "tool_result", name=tools[code])
            if mode == "model" and tool_returns[thread] == sum(TOOLS.values()):
                barrier(thread)

    def failed(code: CodeType, _offset: int, error: BaseException) -> None:
        if code is not guard or getattr(error, "status", None) != 404:
            return
        frame = sys._getframe(1)  # noqa: SLF001 -- arguments of the rejected fresh check
        args = frame.f_locals
        thread = str(args["context"].conversation_id)
        if thread in cases:
            boundary = "tool" if args["before_tool"] else "model" if args["before_model"] else None
            # Ordinary model middleware can stop the turn before the provider's own callback.
            while boundary is None and frame.f_back is not None:
                frame = frame.f_back
                if frame.f_code.co_qualname == "RoomCallGuard.awrap_model_call":
                    boundary = "model"
            record(thread, "authorization_denied", status=404, boundary=boundary)

    monitoring.use_tool_id(slot, "room-runtime-turnover")
    try:
        monitoring.register_callback(slot, events.PY_START, enter)
        monitoring.register_callback(slot, events.PY_RETURN, returned)
        monitoring.register_callback(slot, events.PY_UNWIND, failed)
        for code in (model, *tools):
            monitoring.set_local_events(slot, code, events.PY_START | events.PY_RETURN)
        monitoring.set_local_events(slot, stream, events.PY_START)
        # CPython exposes PY_UNWIND only as a global event. Ignore every unrelated function.
        monitoring.set_events(slot, events.PY_UNWIND)
        yield
    finally:
        monitoring.set_events(slot, 0)
        for code in (model, stream, *tools):
            monitoring.set_local_events(slot, code, 0)
        for event in (events.PY_START, events.PY_RETURN, events.PY_UNWIND):
            monitoring.register_callback(slot, event, None)
        monitoring.free_tool_id(slot)


def read_events(file: Path) -> list[dict]:
    if not file.exists():
        return []
    # The observer appends one newline-terminated record per event in its worker process.
    with file.open(encoding="ascii") as stream:
        return [json.loads(line) for line in stream if line.endswith("\n")]


async def wait_barrier(file: Path) -> None:
    async with asyncio.timeout(120):
        while not any(row["event"] == "barrier" for row in read_events(file)):  # noqa: ASYNC110 -- separate process
            await asyncio.sleep(0.1)


async def _wait_for_revocation(actor: UUID, relation: str, resource: str) -> None:
    from datetime import UTC, datetime

    from app.authz.client import CheckQuery, open_client
    from app.config import settings

    query = CheckQuery(
        user=f"user:{actor}",
        relation=relation,
        object=resource,
        context={"current_time": datetime.now(UTC).isoformat()},
    )
    async with open_client(settings) as fga, asyncio.timeout(20):
        while await fga.check(query, consistency="HIGHER_CONSISTENCY"):  # noqa: ASYNC110
            await asyncio.sleep(0.1)


async def verify(fixture: WorkFixture, workers: WorkProcesses, observations: Path) -> dict:
    from room_http import checked, give, revoke, roster
    from work_runtime import wait_run

    [active_worker] = [
        entry for entry in workers.history if entry["role"] == "worker" and not entry.get("stopped")
    ]
    summaries = {}
    agent = fixture.agent_c
    for mode in ("control", "tool", "model", "member"):
        # Closing the requester's membership ends its period. Use a fresh room for this case.
        case_fixture = await fixture.sibling_room() if mode == "member" else fixture
        path = f"/api/rooms/{case_fixture.room_id}/agents"
        sample = uuid4().hex
        ledger = observations / f"{sample}.jsonl"
        release = observations / f"{sample}.release"
        await case_fixture.configure_script(
            agent, f"E2E_TOOL_GROUP_ROOMS_AUTH_{mode.upper()}_{sample.upper()}"
        )
        message = await case_fixture.approved(agent_ids=[agent])
        request = await case_fixture.admit(message, [agent])
        async with case_fixture.client("manager") as manager:
            changed = False
            try:
                if mode != "control":
                    await wait_barrier(ledger)
                    if mode == "tool":
                        await checked(manager, "DELETE", path + f"/{agent}", 204)
                    elif mode == "member":
                        await revoke(manager, case_fixture.room_grant_id)
                    else:
                        await revoke(manager, case_fixture.agent_grants[agent])
                    changed = True
                    if mode == "tool":
                        current = await roster(manager, str(case_fixture.room_id))
                        assert all(row["agent_id"] != str(agent) for row in current["agents"])
                    elif mode == "member":
                        await _wait_for_revocation(
                            case_fixture.requester_id, "can_request", f"room:{case_fixture.room_id}"
                        )
                    else:
                        await _wait_for_revocation(
                            case_fixture.requester_id, "can_run", f"agent:{agent}"
                        )
                    release.touch(exist_ok=False)
                run, conversation, status = await wait_run(case_fixture, request.id)
            finally:
                if mode != "control":
                    release.touch(exist_ok=True)
                if changed and mode == "tool":
                    await checked(
                        manager,
                        "POST",
                        path,
                        201,
                        json={"agent_id": str(agent), "role": "member"},
                    )
                elif changed and mode == "member":
                    await give(
                        manager,
                        "room",
                        str(case_fixture.room_id),
                        "user",
                        str(case_fixture.requester_id),
                        "member",
                    )
                elif changed:
                    fixture.agent_grants[agent] = await give(
                        manager,
                        "agent",
                        str(agent),
                        "user",
                        str(fixture.requester_id),
                        "consumer",
                    )
        rows = read_events(ledger)
        assert rows, "Worker never reached the scripted provider"
        assert {r["thread"] for r in rows} == {str(conversation)}
        assert {r["pid"] for r in rows} == {active_worker["pid"]}
        [requests] = [r["names"] for r in rows if r["event"] == "tool_requests"]
        assert Counter(requests) == {"current_datetime": 3, "resolve_relative_date": 1}
        observed = Counter(row["event"] for row in rows)
        assert observed["provider"] == (2 if mode == "control" else 1)
        expected = Counter() if mode in {"member", "tool"} else Counter(TOOLS)
        for event in ("tool", "tool_result"):
            assert Counter(r["name"] for r in rows if r["event"] == event) == expected
        if mode == "control":
            assert status == "completed"
            assert not observed["authorization_denied"]
        else:
            assert status in {"failed", "canceled"}
            after = rows[next(i for i, row in enumerate(rows) if row["event"] == "release") + 1 :]
            expected_boundary = "model" if mode == "model" else "tool"
            assert any(
                r["event"] == "authorization_denied" and r["boundary"] == expected_boundary
                for r in after
            ), f"Fresh {expected_boundary} dispatch did not return a permission denial"
            assert all(r["event"] not in {"provider", "provider_stream", "tool"} for r in after)
        summaries[mode] = {
            "run_id": str(run),
            "status": status,
            "worker_pid": rows[0]["pid"],
            "provider_calls": observed["provider"],
            "provider_streams": observed["provider_stream"],
            "tool_calls": observed["tool"],
            "authorization_denials": observed["authorization_denied"],
        }
    return summaries
