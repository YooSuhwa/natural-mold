import asyncio
from uuid import UUID

from sqlalchemy import select, text

from app.models.execution_contract import Reservation
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationSet as EvaluationSet
from app.routers import skill_evaluations as router
from tests.conftest import TestSession
from tests.integration.agent_evaluation_lane import agent_lane as agent_lane
from tests.skill_intake.agent_admission import quoted_request

REQUEST = {"kind": "agent", "version": 2, "case_indexes": [0]}


async def _blocked_by(db, holder, waiter, lock):
    async with asyncio.timeout(60):
        while True:
            assert not waiter.done(), waiter.result()
            await db.execute(text("SELECT pg_stat_clear_snapshot()"))
            blocked = await db.scalar(
                text(
                    "SELECT 1 FROM pg_stat_activity a JOIN pg_locks l ON l.pid=a.pid "
                    "WHERE a.datname=current_database() AND :holder=ANY(pg_blocking_pids(a.pid)) "
                    "AND ((:lock='advisory' AND l.locktype='advisory' AND NOT l.granted) "
                    "OR (l.relation=to_regclass(:lock) AND l.mode='RowShareLock' AND l.granted))"
                ),
                {"holder": holder, "lock": lock},
            )
            if blocked:
                return


async def test_lock_the_evaluation_set_before_admission_and_replay_once(agent_lane):
    client, path = agent_lane.client, agent_lane.path
    _, body = await quoted_request(client, path, REQUEST)
    set_id = UUID(path.rsplit("/", 1)[1])
    async with asyncio.TaskGroup() as group, TestSession() as owner:
        holder = await owner.scalar(text("SELECT pg_backend_pid()"))
        await owner.scalar(
            select(EvaluationSet.id).where(EvaluationSet.id == set_id).with_for_update()
        )
        requests = [group.create_task(client.post(f"{path}/runs", json=body)) for _ in range(3)]
        await _blocked_by(owner, holder, requests[0], EvaluationSet.__tablename__)
        assert await owner.scalar(select(Run.id)) is None
        await owner.commit()
    responses = [request.result() for request in requests]
    for response in responses:
        assert response.status_code == 201, response.text
    ids = {UUID(r.json()["id"]) for r in responses}
    assert len(ids) == 1
    rid = ids.pop()
    worker = router.skill_evaluation_worker
    queued = worker.pop_next(kind="agent")
    assert queued is not None and queued.run_id == rid
    assert worker.pop_next(kind="agent") is None
    async with TestSession() as owner:
        assert (await owner.scalars(select(Run.id))).one() == rid
        assert await owner.scalar(select(Reservation.state)) is None
    assert not agent_lane.sent()


async def test_standby_capacity_is_serialized_across_sets(agent_lane, monkeypatch):
    client, path = agent_lane.client, agent_lane.path
    root = path.rsplit("/", 1)[0]
    saved = await client.post(root, json={"name": "다른 평가", "evals": [{"input": "과제"}]})
    assert saved.status_code == 201, saved.text
    other = f"{root}/{saved.json()['id']}"
    _, first = await quoted_request(client, path, REQUEST)
    _, second = await quoted_request(client, other, REQUEST)
    worker = router.skill_evaluation_worker
    worker.standby = True
    worker.queue_max_size = 1
    create = router.skill_evaluation_service.create_run
    holding = asyncio.Event()
    resume = asyncio.Event()
    holder = None

    async def pause(db, **kwargs):
        nonlocal holder
        holder = await db.scalar(text("SELECT pg_backend_pid()"))
        holding.set()
        await resume.wait()
        return await create(db, **kwargs)

    monkeypatch.setattr(router.skill_evaluation_service, "create_run", pause)
    async with asyncio.TaskGroup() as group:
        leader = group.create_task(client.post(f"{path}/runs", json=first))
        await asyncio.wait_for(holding.wait(), 60)
        waiter = group.create_task(client.post(f"{other}/runs", json=second))
        async with TestSession() as owner:
            await _blocked_by(owner, holder, waiter, "advisory")
        resume.set()
    assert leader.result().status_code == 201, leader.result().text
    assert waiter.result().status_code == 409, waiter.result().text
    assert waiter.result().json()["error"]["code"] == "SKILL_EVALUATION_QUEUE_FULL"
    async with TestSession() as owner:
        assert (await owner.scalars(select(Run.id))).one() == UUID(leader.result().json()["id"])
        assert await owner.scalar(select(Reservation.state)) is None
    assert worker.pop_next(kind="agent") is None


async def test_cancel_and_completion_are_serialized(agent_lane):
    client, path = agent_lane.client, agent_lane.path
    rid = await agent_lane.submit()
    endpoint = f"{path}/runs/{rid}/cancel"
    async with asyncio.TaskGroup() as group, TestSession() as owner:
        holder = await owner.scalar(text("SELECT pg_backend_pid()"))
        run = await owner.scalar(select(Run).where(Run.id == rid).with_for_update())
        waiter = group.create_task(client.post(endpoint, json={}))
        await _blocked_by(owner, holder, waiter, Run.__tablename__)
        assert run is not None
        run.status = "completed"
        await owner.commit()
    response = waiter.result()
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "SKILL_EVALUATION_RUN_NOT_CANCELLABLE"
    async with TestSession() as owner:
        run = await owner.get_one(Run, rid)
        assert run.status == "completed" and run.cancellation_requested_at is None
