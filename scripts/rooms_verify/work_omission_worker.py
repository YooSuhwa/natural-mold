"""Exercise a missing Rooms execution context in one disposable scripted job worker."""

from __future__ import annotations

import json
import os
import runpy
import sys
from pathlib import Path
from types import CodeType
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID


def main() -> None:
    observer, module, *args = sys.argv[1:]
    db_url = urlsplit(os.environ["DATABASE_URL"])
    directory = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
    if not (
        module == "app.jobs.worker"
        and Path(observer).resolve()
        == Path(__file__).with_name("work_runtime_observer.py").resolve()
        and os.environ.get("E2E_LANE") == "scripted"
        and os.environ.get("MOLDY_DISABLE_ENV_FILE") == "true"
        and os.environ.get("DB_RLS_ENABLED") == "true"
        and db_url.hostname in {"localhost", "127.0.0.1"}
        and db_url.path.startswith("/moldy_e2e_scripted_")
        and directory.resolve().is_relative_to(Path(os.environ["MOLDY_TEST_RUN_ROOT"]).resolve())
    ):
        raise ValueError("Context omission requires the private scripted Rooms worker")

    from langchain_core.tools import BaseTool
    from langgraph.config import get_config

    from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel
    from app.authz.org_context import OrgContext
    from app.authz.room_execution_context import RoomExecutionContext
    from app.exceptions import AppError
    from app.services import conversation_run_queue_worker as queue

    room_id = UUID((directory / "omission-room").read_text(encoding="ascii"))
    original = queue.resolve_agent_context
    target_threads: set[str] = set()
    calls = {
        E2EScriptedChatModel._generate.__code__: "model",
        E2EScriptedChatModel._stream.__code__: "model",
        BaseTool.run.__code__: "tool",
        BaseTool.arun.__code__: "tool",
    }

    def dispatched(code: CodeType, _offset: int) -> None:
        if not target_threads:
            return
        try:
            thread_id = get_config().get("configurable", {}).get("thread_id")
        except RuntimeError:
            thread_id = None
        if thread_id is None or str(thread_id) in target_threads:
            with (directory / "omission-dispatches").open("a", encoding="ascii") as receipt:
                receipt.write(calls[code] + "\n")

    def record(event: str, context: RoomExecutionContext, **evidence: object) -> None:
        with (directory / "omission-worker.jsonl").open("a", encoding="ascii") as receipt:
            row = {
                "event": event,
                "worker_pid": os.getpid(),
                "conversation_id": str(context.conversation_id),
                "assignment_id": str(context.assignment_id),
                "run_id": str(context.run_id),
                "input_id": str(context.input_id),
                **evidence,
            }
            receipt.write(json.dumps(row, ensure_ascii=True) + "\n")

    async def omit_room_authority(*args: Any, context: OrgContext, **kwargs: Any) -> Any:
        if not isinstance(context, RoomExecutionContext) or context.room_id != room_id:
            return await original(*args, context=context, **kwargs)
        target_threads.add(str(context.conversation_id))
        actor = OrgContext(
            org_id=context.org_id,
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            is_super_user=context.is_super_user,
        )
        record("context_omitted", context)
        try:
            result = await original(*args, context=actor, **kwargs)
        except AppError as exc:
            record("resolver_denied", context, status=exc.status, code=exc.code)
            raise
        record("resolver_accepted", context)
        return result

    monitoring = sys.monitoring
    slot = next(i for i in (4, 3, 0, 1) if monitoring.get_tool(i) is None)
    monitoring.use_tool_id(slot, "room-omission-effects")
    try:
        monitoring.register_callback(slot, monitoring.events.PY_START, dispatched)
        for code in calls:
            monitoring.set_local_events(slot, code, monitoring.events.PY_START)
        queue.resolve_agent_context = omit_room_authority
        sys.argv = [observer, module, *args]
        runpy.run_path(observer, run_name="__main__")
    finally:
        queue.resolve_agent_context = original
        for code in calls:
            monitoring.set_local_events(slot, code, 0)
        monitoring.register_callback(slot, monitoring.events.PY_START, None)
        monitoring.free_tool_id(slot)


if __name__ == "__main__":
    main()
