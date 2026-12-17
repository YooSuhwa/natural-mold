"""Resume only pre-dispatch launches belonging to the sealed wait."""

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from itertools import count
from typing import Any

from langchain_core.runnables.config import set_config_context

from app.chat_recovery.fence import RunFence, current_run_fence
from app.team.access import deny
from app.team.split import Dispatch, Launch, start_child


@dataclass
class Restart:
    fence: RunFence
    token: str = field(repr=False)
    call_id: str
    launches: list[tuple[Launch, dict[str, Any]]]


pending: ContextVar[Restart | None] = ContextVar("team_replacement", default=None)


async def restore_workers(request, context: Dispatch, workers, execute):
    from langgraph._internal._constants import CONFIG_KEY_SCRATCHPAD

    restart = pending.get()
    if not restart or not restart.launches:
        return
    if restart.call_id != context.call_id:
        raise deny()
    while restart.launches:
        item, args = restart.launches.pop()
        child = context.children.get(str(args.get("subagent_type")))
        if (
            item.fence != current_run_fence()
            or item.key in workers
            or not child
            or child.child_id != item.path
        ):
            raise deny()
        workers[item.key] = item
        config = request.runtime.config.copy()
        config["configurable"] = {**config["configurable"], "checkpoint_ns": item.namespace}
        if scratchpad := config["configurable"].get(CONFIG_KEY_SCRATCHPAD):
            config["configurable"][CONFIG_KEY_SCRATCHPAD] = replace(
                scratchpad, subgraph_counter=count().__next__
            )
        runtime = replace(request.runtime, tool_call_id=item.tool_call_id, config=config)
        original = replace(
            request,
            runtime=runtime,
            tool_call={**request.tool_call, "args": args, "id": item.tool_call_id},
        )
        with set_config_context(config) as ctx:
            item.worker = asyncio.create_task(
                start_child(item, original, execute, child), context=ctx.copy()
            )
