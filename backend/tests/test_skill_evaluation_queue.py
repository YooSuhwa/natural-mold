import asyncio
from uuid import UUID, uuid4

import pytest

from app.services.skill_evaluation_queue import (
    SkillEvaluationQueue,
    SkillEvaluationQueueFull,
    SkillEvaluationQueueItem,
)

A, B, USER = uuid4(), uuid4(), uuid4()


def enqueue(queue: SkillEvaluationQueue, kind: str, tenant: UUID = A) -> UUID:
    run_id = uuid4()
    queue.enqueue(run_id, tenant_id=tenant, user_id=USER, kind=kind)
    return run_id


@pytest.mark.parametrize(("busy", "other"), [("agent", "answer"), ("answer", "agent")])
def test_capacity_reservations_and_duplicates_are_per_kind(busy: str, other: str) -> None:
    queue = SkillEvaluationQueue(queue_max_size=1)
    queue.reserve_slot(kind=busy)
    with pytest.raises(SkillEvaluationQueueFull):
        enqueue(queue, busy)
    queue.release_slot(kind=other)
    with pytest.raises(SkillEvaluationQueueFull):
        queue.reserve_slot(kind=busy)
    run = enqueue(queue, other)
    queue.enqueue(run, tenant_id=A, user_id=USER, kind=busy, reserved=True)
    with pytest.raises(SkillEvaluationQueueFull):
        queue.reserve_slot(kind=busy)
    busy_item = queue.pop_next(kind=busy)
    assert busy_item == SkillEvaluationQueueItem(run, A, USER, busy)
    queue.reserve_slot(kind=busy)
    queue.enqueue(run, tenant_id=A, user_id=USER, kind=busy, reserved=True)
    assert queue.pop_next(kind=busy) is None
    second = enqueue(queue, busy)
    assert queue.pop_next(kind=other) == SkillEvaluationQueueItem(run, A, USER, other)
    assert queue.pop_next(kind=busy) == SkillEvaluationQueueItem(second, A, USER, busy)


def test_each_kind_uses_its_own_company_fair_share_and_fifo() -> None:
    queue = SkillEvaluationQueue()
    first_agent = enqueue(queue, "agent")
    oldest_answer = enqueue(queue, "answer")
    enqueue(queue, "answer", B)
    second_agent = enqueue(queue, "agent")
    other_agent = enqueue(queue, "agent", B)
    assert queue.pop_next(kind="agent") == SkillEvaluationQueueItem(first_agent, A, USER, "agent")
    assert queue.pop_next() == SkillEvaluationQueueItem(oldest_answer, A, USER)
    assert queue.pop_next(kind="agent") == SkillEvaluationQueueItem(other_agent, B, USER, "agent")
    assert queue.pop_next() is not None
    assert queue.pop_next() is None
    assert queue.pop_next(kind="agent") == SkillEvaluationQueueItem(second_agent, A, USER, "agent")


def test_discard_only_releases_the_cancelled_kind() -> None:
    queue = SkillEvaluationQueue(queue_max_size=1)
    run = enqueue(queue, "answer")
    queue.enqueue(run, tenant_id=A, user_id=USER, kind="agent")
    queue.discard(run, kind="agent")
    queue.discard(run, kind="agent")
    with pytest.raises(SkillEvaluationQueueFull):
        queue.reserve_slot()
    assert queue.pop_next(kind="agent") is None
    queue.reserve_slot(kind="agent")
    assert queue.pop_next() == SkillEvaluationQueueItem(run, A, USER)


@pytest.mark.parametrize("action", ["finish", "cancel", "release"])
def test_vacancy_wakes_the_worker(action: str) -> None:
    queue = SkillEvaluationQueue(queue_max_size=1)
    queue._wake = asyncio.Event()
    if action == "release":
        queue.reserve_slot(kind="agent")
        queue.release_slot(kind="agent")
    else:
        run = enqueue(queue, "agent")
        queue._wake.clear()
        if action == "cancel":
            queue.discard(run, kind="agent")
        else:
            item = queue.pop_next(kind="agent")
            assert item is not None
            queue.finish(item)
    assert queue._wake.is_set()


def test_invalid_kind_or_missing_company_cannot_use_the_answer_queue() -> None:
    queue = SkillEvaluationQueue()
    with pytest.raises(ValueError, match="invalid evaluation kind"):
        queue.reserve_slot(kind="unknown")
    with pytest.raises(ValueError, match="invalid evaluation kind"):
        enqueue(queue, "unknown")
    with pytest.raises(ValueError, match="tenant_id"):
        queue.enqueue(uuid4(), tenant_id=None, user_id=USER, kind="agent")
    assert queue.pop_next() is None
