"""A real evaluation leader killed by the failover test after the first send grant."""

import asyncio
import os

from app.config import settings
from app.database import engine
from app.llm_gateway import transports
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from tests.skill_intake.send_paths import answering


async def never_answer(messages):
    print("sent", flush=True)
    await asyncio.Event().wait()


async def main():
    if not (engine.url.database or "").startswith("moldy_pg_lane_i06_"):
        raise RuntimeError("Requires an isolated RLS database")
    settings.data_root = os.environ["TEST_ROOT"]
    settings.db_rls_enabled = True
    settings.execution_contract_trials = None
    transports.chat_model = answering(never_answer)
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
