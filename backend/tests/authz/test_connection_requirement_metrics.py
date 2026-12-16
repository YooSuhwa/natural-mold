"""Rollout observation "사유별 연결 요구 수": one ``metric=tool_connection_requirement`` line
per connection requirement a start answers with and per optional tool a run is left
without, as codes only (phase, reason, required, resource type, fixable_by): no id, name
or text.

An optional tool's broken connection is counted once, as left out (``required=false``),
when its run records it, not when a resolution finds it (a send is resolved at admission
and again at launch) nor as the requirement its resolution raised. A start that waits
(2-2) counts each requirement it waits for once, when the transaction that opens the wait
commits; a start refused in collect mode counts only what it answers with. With the card
flag off no requirement is made, so none is counted; the settings preview and a wait's
connection check resolve without counting.
"""

from __future__ import annotations

import logging
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.credentials import connection_requirements as requirements
from app.credentials import run_resolution
from app.credentials.run_subject import subject_for_agent
from app.exceptions import AppError
from app.services import chat_service, tool_connection_wait_open
from tests.authz.e01_support import seed
from tests.authz.f05_support import (
    CALLER,
    enforce,
    identity,
    loaded,
    per_user_tool,
    require_links,
    shared_agent,
)
from tests.authz.test_connection_skip_p3 import (
    _build,
    _oauth_server,
    _provider,
    _status,
    _with_required_tool,
)
from tests.authz.unit_scope_fixture import unit_context

ME = f"user:{CALLER}"
METRIC = "metric=tool_connection_requirement"


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> None:
    await seed(db)


@pytest.fixture
def card_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)


@pytest.fixture(autouse=True)
def _info(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage() for record in caplog.records if record.getMessage().startswith(METRIC)
    ]


async def _open_wait(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    agent_id: uuid.UUID,
    collected: list[dict[str, Any]],
) -> None:
    """The start's ``open_input_wait`` without the wait row."""

    async def without_row(_db: AsyncSession, wait: Any, _items: Any) -> Any:
        return wait

    monkeypatch.setattr(tool_connection_wait_open, "_add", without_row)
    await tool_connection_wait_open.open_input_wait(
        db,
        context=unit_context(CALLER),
        conversation_id=uuid.uuid4(),
        agent_id=agent_id,
        input_id=uuid.uuid4(),
        items=collected,
    )


def _line(reason: str, required: bool, resource_type: str) -> str:
    return (
        f"{METRIC} phase=admission reason={reason} required={str(required).lower()} "
        f"resource_type={resource_type} fixable_by=me"
    )


async def test_a_refused_start_counts_its_requirement_by_reason(
    db: AsyncSession, card_on: None, caplog: pytest.LogCaptureFixture
) -> None:
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    await require_links(db, agent)
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{tool.id}"))
    with pytest.raises(AppError) as caught:
        await _build(db, agent, authz)
    assert caught.value.code == "credential_binding_required"
    assert _lines(caplog) == [_line("missing", True, "tool")]


async def test_an_optional_tool_left_out_is_counted_as_not_required(
    db: AsyncSession, card_on: None, caplog: pytest.LogCaptureFixture
) -> None:
    agent = await shared_agent(db)
    await _with_required_tool(db, agent)
    optional = await per_user_tool(db, agent)
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{optional.id}"))
    _, skipped = await _build(db, agent, authz)
    _, again = await _build(db, agent, authz)
    assert [item["reason"] for item in skipped] == ["missing"]
    assert _lines(caplog) == []

    run = SimpleNamespace(metadata_json={})
    requirements.record_skipped(run, skipped)
    requirements.record_skipped(run, again)
    assert _lines(caplog) == [_line("missing", False, "tool")]


async def test_an_optional_server_whose_refresh_is_refused_is_counted_once(
    db: AsyncSession,
    card_on: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    agent = await shared_agent(db)
    server = await _oauth_server(db, agent)
    _provider(monkeypatch, _status(400))
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"mcp_server:{server.id}")
    )
    _, skipped = await _build(db, agent, authz)
    assert [item["reason"] for item in skipped] == ["expired"]
    requirements.record_skipped(SimpleNamespace(metadata_json={}), skipped)
    assert _lines(caplog) == [_line("expired", False, "mcp_server")]


async def test_a_start_that_waits_counts_each_requirement_it_waits_for_once(
    db: AsyncSession,
    card_on: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Collect mode (2-2): a missing binding and a refused refresh, both required."""
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    server = await _oauth_server(db, agent)
    await require_links(db, agent)
    _provider(monkeypatch, _status(400))
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"),
        (ME, "can_use", f"tool:{tool.id}"),
        (ME, "can_use", f"mcp_server:{server.id}"),
    )
    collected: list[dict[str, Any]] = []
    with run_resolution.connections_collected(collected):
        await _build(db, agent, authz)
    assert sorted(item["reason"] for item in collected) == ["expired", "missing"]
    assert _lines(caplog) == []
    await _open_wait(db, monkeypatch, agent.id, collected)
    assert _lines(caplog) == []
    await db.commit()
    assert sorted(_lines(caplog)) == sorted(
        [_line("missing", True, "tool"), _line("expired", True, "mcp_server")]
    )


async def test_a_wait_whose_start_rolls_back_is_not_counted(
    db: AsyncSession,
    card_on: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The start failed after opening its wait (an input already submitted, say)."""
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    await require_links(db, agent)
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{tool.id}"))
    collected: list[dict[str, Any]] = []
    with run_resolution.connections_collected(collected):
        await _build(db, agent, authz)
    await _open_wait(db, monkeypatch, agent.id, collected)
    async with db.begin_nested() as savepoint:
        await savepoint.rollback()
    await db.rollback()
    await db.commit()
    assert _lines(caplog) == []


async def test_a_wait_survives_a_savepoint_and_counts_on_the_outer_commit(
    db: AsyncSession,
    card_on: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    await require_links(db, agent)
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{tool.id}"))
    collected: list[dict[str, Any]] = []
    with run_resolution.connections_collected(collected):
        await _build(db, agent, authz)
    await _open_wait(db, monkeypatch, agent.id, collected)
    async with db.begin_nested() as savepoint:
        await savepoint.rollback()
    async with db.begin_nested():
        pass
    assert _lines(caplog) == []
    await db.commit()
    assert _lines(caplog) == [_line("missing", True, "tool")]


async def test_a_start_refused_in_collect_mode_counts_only_what_it_answers(
    db: AsyncSession,
    card_on: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A missing binding is gathered, then a refresh fails for a while: the start is refused
    with the temporary trouble alone, and the gathered requirement is not counted."""
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    server = await _oauth_server(db, agent)
    await require_links(db, agent)
    _provider(monkeypatch, _status(503))
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"),
        (ME, "can_use", f"tool:{tool.id}"),
        (ME, "can_use", f"mcp_server:{server.id}"),
    )
    collected: list[dict[str, Any]] = []
    with pytest.raises(AppError) as caught, run_resolution.connections_collected(collected):
        await _build(db, agent, authz)
    answered = requirements.requirements_of(caught.value)
    assert [item["reason"] for item in answered] == ["transient"]
    assert [item["reason"] for item in collected] == ["missing"]
    assert _lines(caplog) == [_line("transient", True, "mcp_server")]


async def test_a_requirement_two_agents_of_a_run_wait_for_is_counted_once(
    db: AsyncSession,
    card_on: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A parent and its subagent resolving the same required tool share one wait entry."""
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    await require_links(db, agent)
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{tool.id}"))
    collected: list[dict[str, Any]] = []
    with run_resolution.connections_collected(collected):
        await _build(db, agent, authz)
        await _build(db, agent, authz)
    assert [item["reason"] for item in collected] == ["missing"]
    await _open_wait(db, monkeypatch, agent.id, collected)
    await db.commit()
    assert _lines(caplog) == [_line("missing", True, "tool")]


async def test_without_the_flag_nothing_is_counted(
    db: AsyncSession, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    await require_links(db, agent)
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{tool.id}"))
    with pytest.raises(AppError):
        await _build(db, agent, authz)
    assert _lines(caplog) == []


async def test_the_settings_preview_counts_nothing(
    db: AsyncSession, card_on: None, caplog: pytest.LogCaptureFixture
) -> None:
    agent = await shared_agent(db)
    optional = await per_user_tool(db, agent)
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{optional.id}"))
    skipped: list[dict[str, Any]] = []
    await chat_service.build_tools_config(
        await loaded(db, agent),
        context=unit_context(CALLER),
        db=db,
        identity=identity(agent, CALLER),
        read_only=True,
        preview=True,
        authz=authz,
        skipped=skipped,
    )
    assert [item["reason"] for item in skipped] == ["missing"]
    assert _lines(caplog) == []


async def test_a_wait_check_counts_nothing(
    db: AsyncSession, card_on: None, caplog: pytest.LogCaptureFixture
) -> None:
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    subject = subject_for_agent(
        await loaded(db, agent), unit_context(CALLER), identity(agent, CALLER)
    )
    checked = await requirements.inspect_requirement(
        db,
        subject,
        {"resource": {"type": "tool", "id": str(tool.id)}},
        decided=frozenset({f"tool:{tool.id}"}),
        row=tool,
        tool_names=[tool.name],
    )
    assert [item["reason"] for item in checked.found] == ["missing"]
    assert _lines(caplog) == []
