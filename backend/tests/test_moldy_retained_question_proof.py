from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from app.services.ag_ui_history_input_ids import verified_retained_question_ids
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversation_inbox import OWNER
from tests.test_moldy_retained_question_issued import FIRST, recorded_turn
from tests.test_returned_turns import configured as configured
from tests.test_returned_turns import main_run as main_run
from tests.test_returned_turns import restored as restored


@pytest.mark.usefixtures("detached_reader", "concurrent_sqlite_sessions")
@pytest.mark.parametrize("restored", ["off"], indirect=True)
async def test_retained_question_proof_scope(db, client, restored, monkeypatch):
    _, body, _, a = restored
    monkeypatch.setattr("app.services.ag_ui_submission.wake_queued_start", AsyncMock())
    rid, mid = await recorded_turn(db, client, monkeypatch, body, FIRST, "legacy-postal")
    cid = UUID(a.cid)
    original = (mid, rid, FIRST)
    check = verified_retained_question_ids
    assert await check(db, OWNER, cid, [original]) == {mid}
    for values in (
        [],
        [original, original],
        [original, (mid, uuid4(), FIRST)],
        [(mid, uuid4(), FIRST)],
        [(mid, rid, "different")],
        [(mid.upper(), rid, FIRST)],
        [(str(uuid4()), rid, FIRST)],
        [("not-a-uuid", rid, FIRST)],
    ):
        assert not await check(db, OWNER, cid, values)
    for actor in (
        replace(OWNER, user_id=uuid4()),
        replace(OWNER, org_id=uuid4()),
        replace(OWNER, tenant_id=uuid4()),
    ):
        assert not await check(db, actor, cid, [original])
    assert not await check(db, OWNER, uuid4(), [original])
