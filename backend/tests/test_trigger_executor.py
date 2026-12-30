"""Tests for app.agent_runtime.trigger_executor — scheduled trigger execution."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from unittest.mock import patch

import httpx
import httpx2
import openai
import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.conversation import Conversation
from app.models.model import Model
from app.models.tool import AgentToolLink, Tool
from app.models.user import User
from app.outbound.destination import OutboundBlockedError
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, ensure_unit_scope
from tests.conftest import TEST_USER_ID, TestSession

pytestmark = pytest.mark.usefixtures("legacy_run_executor")
_REQUEST = httpx2.Request("POST", "http://internal.example.test")


async def _seed_full_setup(
    *,
    with_tools: bool = False,
    trigger_status: str = "active",
    tool_definition_key: str = "builtin:web_search",
    tool_name: str = "Web Search",
) -> tuple[uuid.UUID, uuid.UUID]:
    """Create User + Model + Agent + Trigger. Return (trigger_id, agent_id)."""
    async with TestSession() as db:
        user = User(id=TEST_USER_ID, email="test@test.com", name="Test")
        db.add(user)
        model = Model(provider="openai", model_name="gpt-4o", display_name="GPT-4o")
        db.add(model)
        await db.flush()

        await ensure_unit_scope(db, CurrentUser(id=user.id, email=user.email, name=user.name))
        agent = Agent(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            user_id=user.id,
            name="Trigger Agent",
            system_prompt="You are helpful.",
            model_id=model.id,
        )
        db.add(agent)
        await db.flush()

        if with_tools:
            tool = Tool(
                is_system=True,
                name=tool_name,
                definition_key=tool_definition_key,
                description=tool_name,
                org_id=None,
                tenant_id=None,
            )
            db.add(tool)
            await db.flush()
            link = AgentToolLink(agent_id=agent.id, tool_id=tool.id)
            db.add(link)

        trigger = AgentTrigger(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            agent_id=agent.id,
            user_id=user.id,
            trigger_type="interval",
            schedule_config={"interval_minutes": 10},
            input_message="뉴스 검색해줘",
            status=trigger_status,
            run_count=0,
        )
        db.add(trigger)
        await db.commit()
        return trigger.id, agent.id


@pytest.mark.asyncio
async def test_execute_trigger_success():
    """Successful trigger creates conversation, updates state."""
    trigger_id, _ = await _seed_full_setup()

    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            return_value="뉴스 결과입니다",
        ),
        patch(
            "app.agent_runtime.trigger_executor.async_session",
            TestSession,
        ),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    async with TestSession() as db:
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        assert trigger.run_count == 1
        assert trigger.last_run_at is not None
        from app.models.agent_trigger_run import AgentTriggerRun

        result = await db.execute(
            select(AgentTriggerRun).where(AgentTriggerRun.trigger_id == trigger_id)
        )
        run = result.scalar_one()
        assert run.source == "scheduled"
        assert run.identity_mode == "fixed"
        assert run.agent_runtime_name is not None
        assert run.agent_runtime_name.startswith("agent_")
        assert run.credential_subject_user_id == TEST_USER_ID
        assert run.duration_ms is not None
        assert run.duration_ms >= 0
        assert run.thread_id == str(run.conversation_id)
        assert run.output_preview == "뉴스 결과입니다"


@pytest.mark.asyncio
async def test_execute_trigger_not_found():
    """Non-existent trigger should return early without error."""
    fake_id = str(uuid.uuid4())

    with patch(
        "app.agent_runtime.trigger_executor.async_session",
        TestSession,
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(fake_id)


@pytest.mark.asyncio
async def test_execute_trigger_inactive():
    """Inactive trigger should be skipped."""
    trigger_id, _ = await _seed_full_setup(trigger_status="paused")

    with patch(
        "app.agent_runtime.trigger_executor.async_session",
        TestSession,
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    async with TestSession() as db:
        from sqlalchemy import select

        from app.models.agent_trigger_run import AgentTriggerRun

        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        assert trigger.run_count == 0
        assert trigger.last_status == "skipped"
        result = await db.execute(
            select(AgentTriggerRun).where(AgentTriggerRun.trigger_id == trigger_id)
        )
        run = result.scalar_one()
        assert run.status == "skipped"


@pytest.mark.asyncio
async def test_execute_trigger_agent_not_found():
    """If the agent is deleted, trigger should set status to error."""
    async with TestSession() as db:
        user = User(id=TEST_USER_ID, email="test@test.com", name="Test")
        db.add(user)
        await db.flush()
        await ensure_unit_scope(db, CurrentUser(id=user.id, email=user.email, name=user.name))

        fake_agent_id = uuid.uuid4()
        trigger = AgentTrigger(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            agent_id=fake_agent_id,
            user_id=user.id,
            trigger_type="interval",
            schedule_config={"interval_minutes": 10},
            input_message="test",
            status="active",
            run_count=0,
        )
        db.add(trigger)
        await db.commit()
        trigger_id = trigger.id

    with patch(
        "app.agent_runtime.trigger_executor.async_session",
        TestSession,
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    async with TestSession() as db:
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        assert trigger.status == "active"
        assert await db.scalar(select(AgentTriggerRun.id)) is None


@pytest.mark.asyncio
async def test_execute_trigger_execution_error():
    """Agent execution failure records a failed run without success-counting it."""
    trigger_id, _ = await _seed_full_setup()

    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            side_effect=RuntimeError("LLM call failed"),
        ),
        patch(
            "app.agent_runtime.trigger_executor.async_session",
            TestSession,
        ),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    async with TestSession() as db:
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        assert trigger.run_count == 0
        assert trigger.last_run_at is not None
        assert trigger.last_status == "failed"
        assert trigger.last_error == "run_failed"


@pytest.mark.asyncio
async def test_a_failed_schedule_shows_a_code_and_logs_the_cause(client: AsyncClient, caplog):
    """The person reads a public code; the exception text stays in the server log."""
    raw = "upstream internal.example.test refused"
    trigger_id, _ = await _seed_full_setup()
    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            side_effect=RuntimeError(raw),
        ),
        patch("app.agent_runtime.trigger_executor.async_session", TestSession),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    runs = await client.get(f"/api/triggers/{trigger_id}/runs")
    schedules = await client.get("/api/triggers")
    async with TestSession() as db:
        stored = await db.scalar(select(AgentTriggerRun.error_message))

    assert [run["error_message"] for run in runs.json()] == [stored] == ["run_failed"]
    assert [item["last_error"] for item in schedules.json()] == ["run_failed"]
    assert raw in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (openai.APITimeoutError(request=_REQUEST), "provider_timeout"),
        (openai.APIConnectionError(request=_REQUEST), "provider_disconnected"),
        (httpx.ConnectError("internal.example.test down"), "external_service_disconnected"),
        (OutboundBlockedError("host 'internal.example.test'"), "external_address_blocked"),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, Exception) else "",
)
async def test_a_schedule_that_lost_a_connection_names_the_cause(failure, code):
    trigger_id, _ = await _seed_full_setup()
    with (
        patch("app.agent_runtime.trigger_executor.execute_agent_invoke", side_effect=failure),
        patch("app.agent_runtime.trigger_executor.async_session", TestSession),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    async with TestSession() as db:
        assert await db.scalar(select(AgentTriggerRun.error_message)) == code


@pytest.mark.asyncio
async def test_a_failure_saved_with_raw_text_is_read_without_it(client: AsyncClient):
    raw = "Error code: 500 - {'error': {'message': 'http://internal.example.test:8080'}}"
    trigger_id, _ = await _seed_full_setup()
    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            side_effect=RuntimeError("down"),
        ),
        patch("app.agent_runtime.trigger_executor.async_session", TestSession),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))
    async with TestSession() as db:
        await db.execute(update(AgentTriggerRun).values(error_message=raw))
        await db.execute(update(AgentTrigger).values(last_error=raw))
        await db.commit()

    runs = await client.get(f"/api/triggers/{trigger_id}/runs")
    schedules = await client.get("/api/triggers")

    assert [run["error_message"] for run in runs.json()] == ["run_failed"]
    assert [item["last_error"] for item in schedules.json()] == ["run_failed"]


@pytest.mark.asyncio
async def test_execute_trigger_run_count_incremented():
    """Run count should increment on each successful execution."""
    trigger_id, _ = await _seed_full_setup()

    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            return_value="done",
        ),
        patch(
            "app.agent_runtime.trigger_executor.async_session",
            TestSession,
        ),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    async with TestSession() as db:
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        assert trigger.run_count == 1


@pytest.mark.asyncio
async def test_execute_trigger_run_now_records_source():
    """Forced runs should be marked as run_now in run history."""
    trigger_id, _ = await _seed_full_setup()

    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            return_value="manual result",
        ),
        patch(
            "app.agent_runtime.trigger_executor.async_session",
            TestSession,
        ),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id), force=True)

    async with TestSession() as db:
        from app.models.agent_trigger_run import AgentTriggerRun

        result = await db.execute(
            select(AgentTriggerRun).where(AgentTriggerRun.trigger_id == trigger_id)
        )
        run = result.scalar_one()
        assert run.source == "run_now"
        assert run.output_preview == "manual result"


@pytest.mark.asyncio
async def test_execute_trigger_completes_when_max_runs_reached():
    """A successful run that reaches max_runs should complete the trigger."""
    trigger_id, _ = await _seed_full_setup()
    async with TestSession() as db:
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        trigger.max_runs = 1
        await db.commit()

    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            return_value="done",
        ),
        patch(
            "app.agent_runtime.trigger_executor.async_session",
            TestSession,
        ),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    async with TestSession() as db:
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        assert trigger.run_count == 1
        assert trigger.status == "completed"
        assert trigger.next_run_at is None


@pytest.mark.asyncio
async def test_execute_trigger_skips_when_max_runs_already_reached():
    """A trigger past max_runs should not invoke the agent again."""
    trigger_id, _ = await _seed_full_setup()
    async with TestSession() as db:
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        trigger.max_runs = 1
        trigger.run_count = 1
        await db.commit()

    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            return_value="done",
        ) as mock_invoke,
        patch(
            "app.agent_runtime.trigger_executor.async_session",
            TestSession,
        ),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    mock_invoke.assert_not_called()
    async with TestSession() as db:
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        assert trigger.status == "completed"
        assert trigger.last_status == "skipped"


@pytest.mark.asyncio
async def test_execute_trigger_auto_pauses_after_failure_threshold():
    """Repeated failures should pause the trigger when configured."""
    trigger_id, _ = await _seed_full_setup()
    async with TestSession() as db:
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        trigger.auto_pause_after_failures = 1
        await db.commit()

    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            side_effect=RuntimeError("provider down"),
        ),
        patch(
            "app.agent_runtime.trigger_executor.async_session",
            TestSession,
        ),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    async with TestSession() as db:
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        assert trigger.failure_count == 1
        assert trigger.status == "paused"
        assert trigger.last_error == "run_failed"


@pytest.mark.asyncio
async def test_execute_trigger_passes_messages():
    """User message should be passed to execute_agent_invoke."""
    trigger_id, _ = await _seed_full_setup()

    captured_args: list = []
    captured_kwargs: dict = {}

    async def mock_invoke(*args, **kwargs):
        captured_args.extend(args)
        captured_kwargs.update(kwargs)
        return "Part1 Part2"

    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            side_effect=mock_invoke,
        ),
        patch(
            "app.agent_runtime.trigger_executor.async_session",
            TestSession,
        ),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    assert captured_args[0].provider_api_keys == {"openai": "test-api-key"}
    assert captured_args[0].runtime_policy.source == "legacy_compat"
    async with TestSession() as session:
        firing = (
            await session.scalars(select(AgentTriggerRun).filter_by(trigger_id=trigger_id))
        ).one()
        expected = str(uuid.uuid5(firing.id, "moldy.schedule.input.v1"))
    assert captured_args[1] == [{"role": "user", "content": "뉴스 검색해줘", "id": expected}]
    assert captured_kwargs["moldy_source"] == "trigger"
    assert captured_kwargs["run_id"]


@pytest.mark.asyncio
async def test_execute_trigger_creates_conversation():
    """A schedule-thread conversation should be created for the trigger run."""
    trigger_id, agent_id = await _seed_full_setup()

    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            return_value="ok",
        ),
        patch(
            "app.agent_runtime.trigger_executor.async_session",
            TestSession,
        ),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    async with TestSession() as db:
        result = await db.execute(select(Conversation).where(Conversation.agent_id == agent_id))
        convs = result.scalars().all()
        assert len(convs) == 1
        assert convs[0].title is not None
        assert "스케줄:" in convs[0].title
        assert convs[0].unread_count == 1
        assert convs[0].last_activity_at.replace(tzinfo=None) == convs[0].last_unread_at
        assert convs[0].last_activity_source == "schedule"


@pytest.mark.asyncio
async def test_execute_trigger_new_per_run_creates_a_new_conversation_each_time():
    """new_per_run policy should not reuse the previous schedule conversation."""
    trigger_id, agent_id = await _seed_full_setup()
    async with TestSession() as db:
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        trigger.conversation_policy = "new_per_run"
        await db.commit()

    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            return_value="ok",
        ),
        patch(
            "app.agent_runtime.trigger_executor.async_session",
            TestSession,
        ),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))
        await execute_trigger(str(trigger_id))

    async with TestSession() as db:
        result = await db.execute(select(Conversation).where(Conversation.agent_id == agent_id))
        convs = result.scalars().all()
        assert len(convs) == 2
        assert all(conv.unread_count == 1 for conv in convs)


@pytest.mark.asyncio
async def test_execute_trigger_selected_conversation_uses_target_conversation():
    """selected_conversation policy should write into the configured conversation."""
    trigger_id, agent_id = await _seed_full_setup()
    async with TestSession() as db:
        target = Conversation(
            agent_id=agent_id,
            title="기존 대화",
            user_id=TEST_USER_ID,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            agent_name_snapshot="Trigger Agent",
            last_activity_at=datetime.now(UTC),
        )
        db.add(target)
        await db.flush()
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        trigger.conversation_policy = "selected_conversation"
        trigger.target_conversation_id = target.id
        await db.commit()
        target_id = target.id

    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            return_value="ok",
        ),
        patch(
            "app.agent_runtime.trigger_executor.async_session",
            TestSession,
        ),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    async with TestSession() as db:
        target = await db.get(Conversation, target_id)
        assert target is not None
        assert target.unread_count == 1
        result = await db.execute(select(Conversation).where(Conversation.agent_id == agent_id))
        assert len(result.scalars().all()) == 1


@pytest.mark.asyncio
async def test_execute_trigger_with_tools_config():
    """Greenfield tools_config carries definition_key + decrypted credentials."""
    trigger_id, _ = await _seed_full_setup(with_tools=True)

    captured_args: list = []

    async def mock_invoke(*args, **kwargs):
        captured_args.extend(args)
        return "ok"

    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            side_effect=mock_invoke,
        ),
        patch(
            "app.agent_runtime.trigger_executor.async_session",
            TestSession,
        ),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    cfg = captured_args[0]
    assert len(cfg.tools_config) == 1
    entry = cfg.tools_config[0]
    assert entry["definition_key"] == "builtin:web_search"
    assert entry["credentials"] is None
    assert entry["credential_id"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("policy", "mode"), [("inbox", "wait"), ("blocked", "block")])
async def test_a_tool_needing_approval_no_longer_fails_the_whole_schedule_run(
    policy: str, mode: str
):
    """17.3: the run starts; only the call that needs approval waits or is BLOCKED."""
    trigger_id, _ = await _seed_full_setup(
        with_tools=True,
        tool_definition_key="gmail_send",
        tool_name="Gmail Send",
    )
    async with TestSession() as db:
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        trigger.approval_policy = policy
        await db.commit()

    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            return_value="메일은 승인 뒤 보냅니다",
        ) as mock_invoke,
        patch("app.agent_runtime.trigger_executor.async_session", TestSession),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    [call] = mock_invoke.call_args_list
    assert call.args[0].unattended_approval == mode
    async with TestSession() as db:
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        assert (trigger.last_status, trigger.run_count) == ("success", 1)


@pytest.mark.asyncio
async def test_execute_trigger_passes_user_message():
    """The trigger's input_message should be passed as messages_history to agent."""
    trigger_id, _ = await _seed_full_setup()

    captured_args: list = []

    async def mock_invoke(*args, **kwargs):
        captured_args.extend(args)
        return "ok"

    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            side_effect=mock_invoke,
        ),
        patch(
            "app.agent_runtime.trigger_executor.async_session",
            TestSession,
        ),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))

    async with TestSession() as session:
        firing = (
            await session.scalars(select(AgentTriggerRun).filter_by(trigger_id=trigger_id))
        ).one()
        expected = str(uuid.uuid5(firing.id, "moldy.schedule.input.v1"))
    assert captured_args[1] == [{"role": "user", "content": "뉴스 검색해줘", "id": expected}]


async def _insert_running_run(
    trigger_id: uuid.UUID,
    agent_id: uuid.UUID,
    *,
    started_at=None,
) -> uuid.UUID:
    """Seed an in-flight (status=running) run row for the trigger."""
    from app.models.agent_trigger_run import AgentTriggerRun

    async with TestSession() as db:
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        run = AgentTriggerRun(
            trigger_id=trigger_id,
            agent_id=agent_id,
            trigger_name_snapshot=trigger.name,
            user_id=TEST_USER_ID,
            input_message="in flight",
            status="running",
        )
        if started_at is not None:
            run.started_at = started_at
        db.add(run)
        await db.commit()
        return run.id


@pytest.mark.asyncio
async def test_execute_trigger_skips_when_run_in_flight():
    """A scheduled fire must not double-run while a run is in flight."""
    trigger_id, agent_id = await _seed_full_setup()
    in_flight_id = await _insert_running_run(trigger_id, agent_id)

    with patch("app.agent_runtime.trigger_executor.async_session", TestSession):
        from app.agent_runtime.trigger_executor import execute_trigger

        result = await execute_trigger(str(trigger_id))

    assert result is None
    async with TestSession() as db:
        from app.models.agent_trigger_run import AgentTriggerRun

        rows = (
            (
                await db.execute(
                    select(AgentTriggerRun).where(AgentTriggerRun.trigger_id == trigger_id)
                )
            )
            .scalars()
            .all()
        )
        assert [row.id for row in rows] == [in_flight_id]


@pytest.mark.asyncio
async def test_run_now_returns_the_completed_run_from_the_request_session(
    client: AsyncClient,
) -> None:
    trigger_id, _ = await _seed_full_setup()
    with (
        patch("app.agent_runtime.trigger_executor.execute_agent_invoke", return_value="result"),
        patch("app.agent_runtime.trigger_executor.async_session", TestSession),
    ):
        response = await client.post(f"/api/triggers/{trigger_id}/run-now")

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["source"], body["output_preview"]) == (
        "success",
        "run_now",
        "result",
    )
    assert body["error_message"] is None


@pytest.mark.asyncio
async def test_run_now_returns_conflict_when_run_in_flight(client):
    """run-now (which bypasses APScheduler dedup) must 409 instead of double-running."""
    trigger_id, agent_id = await _seed_full_setup()
    await _insert_running_run(trigger_id, agent_id)

    with patch("app.agent_runtime.trigger_executor.async_session", TestSession):
        resp = await client.post(f"/api/triggers/{trigger_id}/run-now")

    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_execute_trigger_never_fabricates_ack_for_stale_running_run():
    """Elapsed time alone must not release a legacy running claim."""
    trigger_id, agent_id = await _seed_full_setup()
    stale_started = datetime(2020, 1, 1)
    await _insert_running_run(trigger_id, agent_id, started_at=stale_started)

    with (
        patch(
            "app.agent_runtime.trigger_executor.execute_agent_invoke",
            return_value="ok",
        ),
        patch("app.agent_runtime.trigger_executor.async_session", TestSession),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        run = await execute_trigger(str(trigger_id))

    assert run is None
