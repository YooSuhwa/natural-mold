import asyncio
import json
import os
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from app.config import settings
from app.database import engine
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.skills.intake import agent_transport
from tests.integration.agent_evaluation_providers import local_dependencies, model_response


def signal(phase: str, **data) -> None:
    print("handoff " + json.dumps({"phase": phase, **data}), flush=True)


def pause_worker(stack: ExitStack, phase: str, events: Path) -> None:
    from app.skills.intake import agent_budget, agent_run
    from app.skills.intake.agent_caller import AgentCaller

    stack.enter_context(
        patch.object(agent_run, "evaluation_sandbox_reason", AsyncMock(return_value=None))
    )
    claim = agent_budget.claim_slot
    settle = AgentCaller._settle
    execute = SkillEvaluationWorker.run_once
    current = {}

    async def checkpoint(stage, **receipt):
        if stage == phase:
            signal(stage, **current, **receipt)
            await asyncio.Event().wait()

    async def observe_claim(db, context, slot, *, started_at):
        grant = await claim(db, context, slot, started_at=started_at)
        assert grant.send and db.in_transaction()
        current.update(attempt_id=str(grant.attempt_id), slot=slot)
        if phase in ("before_commit", "granted"):
            commit = db.commit

            async def commit_grant():
                await checkpoint("before_commit")
                await commit()
                assert not db.in_transaction()
                await checkpoint("granted")

            stack.enter_context(patch.object(db, "commit", commit_grant))
        return grant

    async def receive(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path.endswith("/chat/completions")
        with events.open("a") as stream:
            print(
                json.dumps({**current, "model": json.loads(request.content)["model"]}), file=stream
            )
        await checkpoint("sent")
        return model_response()

    async def before_settlement(self, slot, grant, reply, stamp):
        assert current == {"attempt_id": str(grant.attempt_id), "slot": slot}
        assert reply.reason_code is None
        await checkpoint(
            "reply", cost=str(reply.cost_usd), usage=reply.usage_metadata, stamp=stamp.isoformat()
        )
        return await settle(self, slot, grant, reply, stamp)

    async def observe_exit(*args, **kwargs):
        try:
            run = await execute(*args, **kwargs)
            signal("finished", status=run.status if run else None)
            return run
        except BaseException as exc:
            signal("aborted", reason=type(exc).__name__)
            raise

    stack.enter_context(patch.object(agent_budget, "claim_slot", observe_claim))
    stack.enter_context(patch.object(AgentCaller, "_settle", before_settlement))
    stack.enter_context(patch.object(SkillEvaluationWorker, "run_once", observe_exit))
    stack.enter_context(
        patch.object(
            agent_transport,
            "outbound_http_client",
            lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(receive)),
        )
    )


async def main():
    if not (engine.url.database or "").startswith("moldy_pg_lane_i06_"):
        raise RuntimeError("Requires an isolated RLS database")
    settings.data_root = os.environ["TEST_ROOT"]
    worker = SkillEvaluationWorker()
    with ExitStack() as stack:
        local_dependencies(stack)
        pause_worker(stack, os.environ["PHASE"], Path(os.environ["MODEL_EVENTS"]))
        try:
            if not await worker.start(reconcile_stale=True):
                raise RuntimeError("Test process did not acquire leadership")
            await asyncio.Event().wait()
        finally:
            await worker.stop()
            await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
