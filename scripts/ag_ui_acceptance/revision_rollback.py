"""Continue saved approval work across a candidate server and its predecessor."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from http_approval import _counts, _docx_skill, _request
from http_common import Gate, Participant, expect_status, open_gate, require
from identities import provision_identities
from processes import command
from stack_workers import worker_pair

_MARKER = "E2E_HITL_APPROVAL"
_PENDING = {
    "runs": 1,
    "resumed": 0,
    "pending": 1,
    "claimed": 0,
    "executions": 0,
    "versions": 0,
}
_COMPLETE = {
    "runs": 2,
    "resumed": 1,
    "pending": 0,
    "claimed": 1,
    "executions": 1,
    "versions": 1,
}


def _base(thread: str) -> str:
    return f"/api/conversations/{thread}"


async def _native_command(
    actor: Participant, thread: str, method: str, params: dict[str, Any]
) -> dict[str, Any]:
    request_id = str(uuid4())
    response = await actor.send(
        "POST",
        f"{_base(thread)}/langgraph/threads/{thread}/commands",
        {"id": request_id, "method": method, "params": params},
    )
    expect_status(response, 200)
    require(
        response.headers.get("x-stream-protocol") == "langgraph_v3",
        "wrong native transport",
    )
    body = response.json()
    require(body.get("id") == request_id, "native request identity changed")
    return body


async def _status(
    actor: Participant, thread: str, run: str, target: str
) -> dict[str, Any]:
    async with asyncio.timeout(75):
        while True:
            state = await actor.json("GET", f"{_base(thread)}/runs/{UUID(run)}")
            if state["status"] == target:
                return state
            require(
                state["status"] in {"accepted", "pending", "queued", "running"},
                f"run settled at {state['status']} while waiting for {target}",
            )
            await asyncio.sleep(0.2)


async def _assert_paused(gate: Gate, case: dict[str, str]) -> str:
    thread, run = case["thread"], case["parent"]
    snap = await gate.owner_b.json("GET", f"{_base(thread)}/ag-ui/snapshot")
    require(snap["runStatus"] == "interrupted", "saved snapshot lost its paused run")
    require(
        snap["physicalInterruptRunId"] == run,
        "saved pause points to a different physical run",
    )
    require(len(snap["interrupts"]) == 1, "expected exactly one restored approval")
    slot = snap["interrupts"][0]
    require(
        slot.get("reason") == "moldy.tool_approval",
        "saved approval is not a tool action",
    )
    require(
        await _counts(gate, thread, case["skill"]) == _PENDING,
        "pause side effects changed",
    )
    if "interrupt" in case:
        require(
            slot["id"] == case["interrupt"],
            "saved interrupt identity changed across revisions",
        )
    return str(slot["id"])


async def _seed(gate: Gate, *, standard: bool) -> dict[str, str]:
    skill = await _docx_skill(gate)
    _, thread = await gate.create_chat(
        "revision rollback", agent_overrides={"skill_ids": [skill]}
    )
    if standard:
        reply = await gate.owner_a.send(
            "POST",
            _base(thread) + "/ag-ui/runs",
            _request(
                thread,
                messages=[{"id": str(uuid4()), "role": "user", "content": _MARKER}],
            ),
        )
        frames = gate.check_sse(reply)
        require(
            frames[-1]["type"] == "RUN_FINISHED"
            and frames[-1]["outcome"]["type"] == "interrupt",
            "candidate did not leave a durable AG-UI pause",
        )
        snap = await gate.owner_b.json("GET", f"{_base(thread)}/ag-ui/snapshot")
        run = str(UUID(snap["physicalInterruptRunId"]))
    else:
        native = await _native_command(
            gate.owner_a,
            thread,
            "run.start",
            {"input": {"messages": [{"role": "user", "content": _MARKER}]}},
        )
        require(native.get("type") == "success", "previous command was refused")
        run = str(UUID(native["result"]["run_id"]))
    await _status(gate.owner_b, thread, run, "interrupted")
    case = {"thread": thread, "parent": run, "skill": skill}
    case["interrupt"] = await _assert_paused(gate, case)
    return case


async def _assert_completed(gate: Gate, case: dict[str, str]) -> dict[str, Any]:
    counts = await _counts(gate, case["thread"], case["skill"])
    require(counts == _COMPLETE, f"approved side effects or lineage changed: {counts}")
    base = _base(case["thread"])
    artifacts = await gate.owner_b.json("GET", base + "/artifacts")
    require(
        len(artifacts) == 1
        and artifacts[0]["status"] == "ready"
        and artifacts[0]["display_name"].endswith(".docx"),
        "approved document could not be read",
    )
    expect_status(await gate.other_b.send("GET", base + "/messages"), 404)
    return counts


async def _seed_previous_builder(gate: Gate) -> str:
    prompt = "Create a Korean assistant for an existing builder session."
    session = await gate.owner_a.json(
        "POST", "/api/builder", {"user_request": prompt}, expected=201
    )
    session_id = str(UUID(session["id"]))
    reply = await gate.owner_a.send(
        "POST", f"/api/builder/{session_id}/messages", {"content": prompt}
    )
    expect_status(reply, 200)
    require("event: interrupt" in reply.text, "previous Builder has no saved question")
    return session_id


async def _resume_previous_builder(gate: Gate, session_id: str) -> dict[str, str]:
    bind = f"/api/builder/{session_id}/conversation"
    expect_status(await gate.other_b.send("PUT", bind), 404)
    adopted = await gate.owner_b.json("PUT", bind)
    require(
        adopted["conversation_id"] == session_id, "Builder replaced the original thread"
    )
    base = _base(session_id) + "/ag-ui"
    saved = await gate.owner_a.json("GET", base + "/snapshot?display=true")
    slots = saved["interrupts"]
    require(
        saved["runStatus"] == "interrupted"
        and len(slots) == 1
        and slots[0]["reason"] == "moldy.ask_user",
        "Builder did not restore the previous question",
    )
    interrupt_id = slots[0]["id"]
    reply = await gate.owner_b.send(
        "POST",
        base + "/runs",
        _request(
            session_id,
            resume=[
                {
                    "interruptId": interrupt_id,
                    "status": "resolved",
                    "payload": {
                        "decisions": [{"type": "respond", "message": "Visitor Desk"}]
                    },
                }
            ],
        ),
    )
    frames = gate.check_sse(reply)
    require(
        frames[-1]["type"] == "RUN_FINISHED", "Builder resume stream did not finish"
    )
    restored = await gate.owner_a.json("GET", base + "/snapshot?display=true")
    slots = restored["interrupts"]
    require(
        restored["runStatus"] == "interrupted"
        and len(slots) == 1
        and slots[0]["reason"] == "moldy.tool_approval"
        and slots[0]["id"] != interrupt_id,
        "Builder did not advance to a new approval after answering the question",
    )
    return {
        "session": session_id,
        "question": interrupt_id,
        "next_approval": slots[0]["id"],
    }


async def probe_phase(phase: str, *, retirement: bool = False) -> None:
    async with open_gate() as gate:
        receipt_path = gate.evidence_dir / "revision-rollback.json"
        if phase == "seed-previous":
            receipt = {"previous_to_candidate": await _seed(gate, standard=False)}
            if retirement:
                receipt["previous_builder"] = {
                    "session": await _seed_previous_builder(gate)
                }
            receipt_path.write_text(json.dumps(receipt, indent=2) + "\n")
            return
        receipt = json.loads(receipt_path.read_text())
        if phase == "continue-candidate":
            case = receipt["previous_to_candidate"]
            if retirement:
                base = _base(case["thread"])
                commands = f"{base}/langgraph/threads/{case['thread']}/commands"
                retired_stream = f"{base}/runs/{case['parent']}/ag-ui-stream"
                expect_status(await gate.owner_b.send("POST", commands, {}), 404)
                expect_status(await gate.owner_b.send("GET", retired_stream), 404)
                expect_status(
                    await gate.owner_b.send("POST", base + "/messages", {}), 405
                )
            interrupt = await _assert_paused(gate, case)
            body = _request(
                case["thread"],
                resume=[
                    {
                        "interruptId": interrupt,
                        "status": "resolved",
                        "payload": {"decisions": [{"type": "approve"}]},
                    }
                ],
            )
            route = _base(case["thread"]) + "/ag-ui/runs"
            for actor in (gate.owner_a, gate.owner_b):
                frames = gate.check_sse(await actor.send("POST", route, body))
                require(
                    frames[-1]["type"] == "RUN_FINISHED"
                    and frames[-1].get("runId") == body["runId"]
                    and (frames[-1].get("outcome") or {"type": "success"})["type"]
                    == "success",
                    "candidate could not continue the previous checkpoint",
                )
            case["after"] = await _assert_completed(gate, case)
            if retirement:
                receipt["previous_builder"] = await _resume_previous_builder(
                    gate, receipt["previous_builder"]["session"]
                )
            receipt["candidate_to_previous"] = await _seed(gate, standard=True)
        elif phase == "continue-previous":
            case = receipt["candidate_to_previous"]
            interrupt = await _assert_paused(gate, case)
            params = {
                "namespace": [],
                "interrupt_id": interrupt,
                "response": {"decisions": [{"type": "approve"}]},
            }
            restored = await _native_command(
                gate.owner_a, case["thread"], "input.respond", params
            )
            require(
                restored.get("type") == "success",
                "previous server could not continue the candidate pause",
            )
            await _status(
                gate.owner_b, case["thread"], restored["result"]["run_id"], "completed"
            )
            case["after"] = await _assert_completed(gate, case)
            await _assert_completed(gate, receipt["previous_to_candidate"])
        else:
            raise ValueError("Unknown rollback probe phase")
        receipt_path.write_text(json.dumps(receipt, indent=2) + "\n")


def run_revision_rollback(
    *,
    previous_backend: Path,
    candidate_backend: Path,
    probe: Path,
    ports_by_label: dict[str, int],
    env: dict[str, str],
    logs: Path,
    record: dict[str, Any],
    verify_db_role: Callable[[], None],
    retirement: bool = False,
) -> None:
    def revision_env(backend: Path) -> dict[str, str]:
        return {
            **env,
            "MOLDY_BACKEND_SOURCE_ROOT": str(backend),
            "SKILL_NODE_MODULES_DIR": str(backend / "skill-node/node_modules"),
        }

    phases = (
        ("seed-previous", previous_backend, True),
        ("continue-candidate", candidate_backend, True),
        ("continue-previous", previous_backend, False),
    )
    observed: list[str] = []
    record["rollback_phases"] = observed
    for phase, backend, migrate in phases:
        scoped_env = revision_env(backend)
        if migrate:
            command(
                f"{phase}-migration",
                [sys.executable, "-m", "alembic", "upgrade", "head"],
                backend,
                scoped_env,
                logs,
            )
            verify_db_role()
        if phase == "continue-candidate" and retirement:
            command(
                "retired-browser-routes",
                [sys.executable, str(probe.with_name("check_browser_routes.py"))],
                backend,
                {**scoped_env, "PYTHONPATH": str(backend)},
                logs,
            )
            record["candidate_browser_routes_retired"] = True
        with worker_pair(
            backend, logs, scoped_env, ports_by_label, record, prefix=phase
        ):
            if phase == "seed-previous":
                identities = provision_identities(
                    env["MOLDY_AGUI_PRIMARY_URL"],
                    env["MOLDY_AGUI_SECONDARY_URL"],
                    env["E2E_USER_EMAIL"],
                    env["E2E_USER_PASSWORD"],
                )
                env.update(identities.environment)
                scoped_env.update(identities.environment)
                record.update(
                    identities=identities.evidence, postgres_role_verified=True
                )
            command(
                phase,
                [
                    sys.executable,
                    str(probe),
                    phase,
                    *(["retirement"] if retirement else []),
                ],
                backend,
                scoped_env,
                logs,
                180,
            )
            observed.append(phase)


if __name__ == "__main__":
    asyncio.run(probe_phase(sys.argv[1], retirement="retirement" in sys.argv[2:]))
