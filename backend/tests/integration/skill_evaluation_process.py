"""A real evaluation leader killed by the failover test after the first send grant."""

import asyncio
import os

from app.config import settings
from app.database import engine
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.skills.intake import paid


class BlockingModel:
    async def ainvoke(self, messages):
        print("sent", flush=True)
        await asyncio.Event().wait()


async def local_model(*args):
    return BlockingModel()


async def main():
    if not (engine.url.database or "").startswith("moldy_pg_lane_i06_"):
        raise RuntimeError("Requires an isolated RLS database")
    settings.data_root = os.environ["TEST_ROOT"]
    settings.db_rls_enabled = True
    settings.execution_contract_trials = None
    paid.provider = local_model
    worker = SkillEvaluationWorker(max_concurrent=1)
    try:
        if not await worker.start(reconcile_stale=True):
            raise RuntimeError("Test process did not acquire leadership")
        await asyncio.sleep(60)
    finally:
        await worker.stop()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
