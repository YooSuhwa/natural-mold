"""Another worker goes on with a run of the main chat that nobody asked for."""

from __future__ import annotations

from functools import partial
from typing import Any
from unittest.mock import AsyncMock

import pytest

from app.agent_runtime.moldy_access import READ_ONLY
from app.agent_runtime.moldy_refused_calls import NOT_ASKED
from app.config import settings
from app.services import returned_turns
from tests.claude_requests import rewritten
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_moldy_read_only_runs import READS, called, switch, tools_of
from tests.test_moldy_sent_requests import SAID, Blocks, Talk, shared
from tests.test_moldy_sent_requests import talk as talk
from tests.test_moldy_sessions import configured as configured
from tests.test_moldy_unasked_runs import SEARCH, left_over, result_of
from tests.test_moldy_unasked_runs import goals as goals

pytestmark = pytest.mark.parametrize("talk", ["saved key"], indirect=True)


async def taken_over(
    talk: Talk, monkeypatch: pytest.MonkeyPatch, *answers: Blocks, **more: Any
) -> list[dict[str, Any]]:
    """What an instruction sends once another worker goes on with its run."""
    monkeypatch.setattr(settings, "chat_stream_retry_providers", ["anthropic"])
    sent = len(talk.wire.requests)
    run = await talk.taken_over(monkeypatch, left_over(talk, *answers), **more)
    assert (run.status, run.owner_generation) == ("completed", 2), run.error_code
    assert run.execution_contract_version is None
    return talk.wire.requests[sent:]


async def test_the_chat_starts_the_same(talk: Talk, monkeypatch: pytest.MonkeyPatch) -> None:
    (first,) = await talk.post("안녕하세요")
    sent = await taken_over(talk, monkeypatch, [SEARCH], SAID)
    await talk.post("고마워요")

    assert NOT_ASKED in result_of(sent, SEARCH)
    assert {shared(body) for body in talk.wire.requests} == {shared(first)}
    assert not rewritten(talk.wire.requests)


async def test_a_withdrawn_result_stays_out(talk: Talk, monkeypatch: pytest.MonkeyPatch) -> None:
    await talk.post("3분기 매출을 조사해 주세요")
    (delivered,) = await talk.result()
    monkeypatch.setattr(returned_turns, "readable_job_conversations", AsyncMock(return_value={}))
    sent = await taken_over(talk, monkeypatch, SAID)

    assert "481" in str(delivered["messages"])
    assert sent and not [body for body in sent if "481" in str(body["messages"])]


@pytest.mark.parametrize("switched", ["before", "meanwhile"])
async def test_a_read_only_chat_stays_read_only(
    talk: Talk, monkeypatch: pytest.MonkeyPatch, switched: str
) -> None:
    if switched == "before":
        await switch(talk)
    await talk.post("안녕하세요")
    call = called(talk, "write_file")
    meanwhile = partial(switch, talk) if switched == "meanwhile" else None
    sent = await taken_over(talk, monkeypatch, [call], SAID, meanwhile=meanwhile)

    assert [tools_of(body) for body in sent] == [READS, READS]
    assert READ_ONLY in result_of(sent, call)
