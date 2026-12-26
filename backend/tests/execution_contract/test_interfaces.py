from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app.authz.execution_access import Pins
from app.services.execution_contract import check_access
from tests.authz.unit_scope_fixture import unit_context
from tests.execution_contract.doubles import Delivery, Inspection, Tool, approval
from tests.execution_contract.test_access import running


async def test_g10_adapter_doubles(db):
    _, actor = await running(db)
    await db.commit()
    assert actor.caller_user_id
    now = datetime.now(UTC)
    later = now + timedelta(minutes=5)
    tool = Tool(uuid4(), "search", "local", 1, True, actor.path_id, "catalog")
    planned = tool.intent("slot", "a" * 64)
    frozen = Inspection(uuid4(), uuid4(), "b" * 64, "valid", later)
    pins = frozen.pins(Pins(unit_context(actor.caller_user_id)), frozen.tree_hash, now)
    good = approval(pins, planned, planned)
    for candidate, code in [
        (good, "allow"),
        (approval(pins, replace(tool, version=2).intent("slot", "a" * 64), planned), "stale"),
        (replace(frozen, state="held").pins(good, frozen.tree_hash, now), "held"),
        (frozen.pins(good, "c" * 64, now), "stale"),
        (frozen.pins(good, frozen.tree_hash, later), "held"),
    ]:
        assert (await check_access(db, actor.participant_id, "send", candidate)).code == code
        await db.commit()
    delivery = Delivery(actor.path_id, uuid4(), now)
    key = uuid4()
    assert not delivery.receive(key, later)
    assert delivery.receive(key, now)
    assert not delivery.receive(key, now)
    assert not delivery.consume(key, now, waiting=True, deadline=later)
    assert delivery.consume(key, now, waiting=False, deadline=later)
    assert not delivery.consume(key, now, waiting=False, deadline=later)
