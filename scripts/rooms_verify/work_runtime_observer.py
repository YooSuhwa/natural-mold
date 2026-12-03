"""Run the original API/worker module with private, marker-scoped observations."""

# ruff: noqa: SLF001 -- observe original code objects with Python monitoring.

from __future__ import annotations

import json
import os
import runpy
import sys
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import CodeType
from typing import Any

_MODEL_CASES = {
    "ROOMS_RUNTIME_CLAIM": "recovered",
    "ROOMS_RUNTIME_CONTROL": "control",
    "ROOMS_RUNTIME_FALLBACK": "fallback",
    "ROOMS_OMISSION_CASE": "omission",
    "ROOMS_BUDGET_QUOTE": "budget_quote",
    "ROOMS_BUDGET_CUTOFF": "budget_cutoff",
}


def observations_for(directory: Path, case: str) -> list[dict[str, Any]]:
    source = directory / "runtime.jsonl"
    if not source.exists():
        return []
    with source.open() as events:
        return [row for line in events if (row := json.loads(line)).get("case") == case]


@contextmanager
def observe_runtime(directory: Path, module: str) -> Iterator[None]:
    from work_runtime_memory import memory_observation

    from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel
    from app.conversation_runs.jobs import _start

    # One append per event on this local filesystem; there can be multiple writers.
    fd = os.open(directory / "runtime.jsonl", os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    monitoring = sys.monitoring
    slot = next(i for i in (4, 3, 0, 1) if monitoring.get_tool(i) is None)
    code_objects = (
        E2EScriptedChatModel._stream.__code__,
        E2EScriptedChatModel._generate.__code__,
        _start.__code__,
    )

    def record(row: dict) -> None:
        row.update(pid=os.getpid(), process=module)
        os.write(fd, (json.dumps(row, ensure_ascii=True) + "\n").encode("ascii"))

    def entered(code: CodeType, _offset: int) -> None:
        args = sys._getframe(1).f_locals
        if code is _start.__code__:
            if module == "app.jobs.worker" and (directory / "record-job-starts").is_file():
                record(
                    {
                        "case": "job_start",
                        "run_id": str(args["run_id"]),
                        "input_id": str(args["input_id"]),
                    }
                )
            # The probe compares the recorded run/input to the committed claim before
            # killing this worker. Its replacement starts after the flag was removed.
            armed = directory / "hold-next-claimed-job"
            if module == "app.jobs.worker" and armed.is_file():
                record(
                    {
                        "case": "held_claim",
                        "run_id": str(args["run_id"]),
                        "input_id": str(args["input_id"]),
                    }
                )
                deadline = time.monotonic() + 45
                while armed.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
            return
        messages = args["messages"]
        marker_text = " ".join(str(m.content) for m in messages if m.type == "system")
        for marker, case in _MODEL_CASES.items():
            if marker in marker_text:
                record({"case": case, "method": code.co_name})
        memory = memory_observation(args["self"], messages)
        if memory:
            record({**memory, "method": code.co_name})

    try:
        monitoring.use_tool_id(slot, "rooms-worker-acceptance")
        try:
            monitoring.register_callback(slot, monitoring.events.PY_START, entered)
            for code in code_objects:
                monitoring.set_local_events(slot, code, monitoring.events.PY_START)
            yield
        finally:
            for code in code_objects:
                monitoring.set_local_events(slot, code, 0)
            monitoring.register_callback(slot, monitoring.events.PY_START, None)
            monitoring.free_tool_id(slot)
    finally:
        os.close(fd)


def main() -> None:
    module = sys.argv[1] if len(sys.argv) >= 2 else None
    if module not in ("app.jobs.worker", "uvicorn"):
        raise SystemExit("Expected app.jobs.worker or uvicorn with its normal arguments")
    if not (
        os.environ.get("MOLDY_DISABLE_ENV_FILE") == "true"
        and os.environ.get("E2E_SCRIPTED_MODEL_ENABLED") == "true"
        and os.environ.get("E2E_LANE") == "scripted"
        and os.environ.get("APP_ENV", "dev") == "dev"
    ):
        raise SystemExit("This observer requires the isolated scripted lane")
    directory = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
    if not directory.is_absolute() or directory.stat().st_mode & 0o077:
        raise SystemExit("Observations require a private, absolute directory")
    sys.path.insert(0, str(Path.cwd()))
    del sys.argv[0]
    with ExitStack() as stack:
        stack.enter_context(observe_runtime(directory, module))
        if module == "app.jobs.worker":
            from work_runtime_turnover import observe_turnover

            stack.enter_context(observe_turnover(directory))
        runpy.run_module(module, run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
