"""A prepared main chat reads its own history from the PostgreSQL checkpointer."""

import pytest

from tests.integration.test_prepared_checkpoint_pg import pg_saver as pg_saver
from tests.test_main_chat_placement import _withdraw
from tests.test_moldy_sent_requests import ask_ninety_times
from tests.test_moldy_sent_requests import completed_local_run as completed_local_run
from tests.test_moldy_sent_requests import configured as configured
from tests.test_moldy_sent_requests import detached_reader as detached_reader
from tests.test_moldy_sent_requests import talk as talk


@pytest.mark.parametrize("talk", ["prepared"], indirect=True)
async def test_a_long_chat_goes_on_without_a_turn_that_was_withdrawn(
    talk, pg_saver, db, configured
):
    talk.saver = pg_saver
    await ask_ninety_times(talk, db, configured)
    await _withdraw(db, await talk.last())
    (sent,) = await talk.post("이어서 정리해 주세요")
    assert "요청88" in str(sent["messages"]) and "요청89" not in str(sent["messages"])
