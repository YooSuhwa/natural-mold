"""Tool connection card, step 3-6: a skill whose user credential is not bound asks for its
key like any other connection.

3-A9: ``resolve_runtime_credentials`` (graph preparation) refuses the start with
``MARKETPLACE_CREDENTIAL_REQUIRED`` carrying one ``missing`` requirement per skill
(``resource.type`` skill, ``connect.kind`` api_key, the skill's name, no secret). The run
worker's general failure path (1-5) keeps it on the run, so the run shows the key card
instead of a failed bubble, and with the wait flag the failed chat input waits for the
server's retry (2-3).

A browser send that waits for its connections (2-2) builds its subagents before it is
accepted: a subagent's missing key joins what the send waits for instead of refusing it,
and a send without the wait header keeps the stage-1 refusal with the key requirement.
Database trouble while a bound key is read is transient, as for an MCP server (1-3): a
503 with a ``transient`` skill requirement that neither the send nor the failed run waits
for, and never a missing-key card for a key that is bound.

3-A17: saving the skill's credential binding asks for the wait's check (2-5), which
releases it and retries the question once; the retried question then runs. The check
resolves the skill's keys the way the run does: a binding the run cannot use (its values
do not open, or the agent's skill link names another key) keeps the wait waiting instead
of retrying a run that fails again, and a key the run never reads (taken from the skill's
settings) does not hold it. Database trouble while the check opens the key is transient
(the wait is checked again later), not a missing key.

The skill, its requirement, the binding, the credential resolution, the queue, the run
worker, the wait and its check job are real. The executor stands in for the graph
preparation: it resolves the run's skills with the real ``resolve_runtime_credentials``
and stops there.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app import scheduler_tool_connection_waits as job
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.credentials import run_resolution
from app.error_codes import marketplace_credential_required
from app.exceptions import AppError
from app.marketplace import credential_requirements
from app.marketplace.skill_runtime import (
    SkillRuntimeDescriptor,
    SkillToolContext,
    resolve_runtime_credentials,
)
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.credential import Credential
from app.models.skill import AgentSkillLink, Skill
from app.models.tool_connection_wait import ToolConnectionWait
from app.services import (
    ag_ui_server_submission,
    conversation_agent_context,
    conversation_run_queue_service,
    conversation_run_queue_worker,
)
from app.services import tool_connection_wait_worker as worker
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.login_fixture import fixture_access
from tests.test_connection_card_queue_p4 import (  # noqa: F401
    _launch_by_worker,
    _snapshot,
    _stored,
    executed,
)
from tests.test_tool_connection_wait_check_p9 import _credential, _make_due

pytestmark = pytest.mark.asyncio

OWNER = unit_context(TEST_USER_ID)


@pytest.fixture
async def scope() -> None:
    """The unit scope (user, company and organization) the skill rows live in."""
    await seed_conversation_with_agent()


@pytest.fixture(autouse=True)
def flags(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    """The card, runtime and wait flags on; the check job leads; its wake-ups recorded."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(settings, "tool_connection_runtime_enabled", True)
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", True)
    woken: list[uuid.UUID] = []

    async def healthy() -> bool:
        return True

    async def spy(conversation_id: uuid.UUID) -> None:
        woken.append(conversation_id)

    monkeypatch.setattr(job, "scheduler_leader_is_healthy", healthy)
    monkeypatch.setattr(job, "_last_tenant", None)
    monkeypatch.setattr(worker, "dispatch_next_for_conversation", spy)
    monkeypatch.setattr(ag_ui_server_submission, "dispatch_next_for_conversation", spy)
    return woken


def _new_skill(name: str = "CRM 보고서", *extra: dict[str, Any]) -> Skill:
    return Skill(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        name=name,
        slug=f"crm-report-{uuid.uuid4().hex[:8]}",
        kind="package",
        size_bytes=0,
        credential_requirements=[
            {
                "key": "crm_login",
                "definition_key": "http_bearer",
                "required": True,
                "label": "CRM",
                "fields": ["token"],
                "injection": "env",
                "scope": "user",
                "env_map": {"CRM_TOKEN": "token"},
            },
            *extra,
        ],
    )


async def _skill(db: AsyncSession, conversation_id: uuid.UUID, skill: Skill | None = None) -> Skill:
    """A skill of the conversation's agent that needs the user's CRM login."""
    conversation = await db.get_one(Conversation, conversation_id)
    skill = skill or _new_skill()
    db.add(skill)
    await db.flush()
    db.add(AgentSkillLink(agent_id=conversation.agent_id, skill_id=skill.id))
    await db.commit()
    return skill


def _context(skill: Skill, tmp_path: Path) -> SkillToolContext:
    descriptor = SkillRuntimeDescriptor(skill.id, skill.slug, skill.name, "", tmp_path, tmp_path)
    return SkillToolContext(
        str(uuid.uuid4()), tmp_path, tmp_path, {skill.slug: descriptor}, tenant_id=TEST_TENANT_ID
    )


def _cfg(skill: Skill, config: dict[str, Any] | None = None) -> Any:
    from app.agent_runtime.runtime_config import AgentConfig

    return AgentConfig(
        provider="openai",
        model_name="fixture",
        api_key=None,
        base_url=None,
        system_prompt="",
        tools_config=[],
        thread_id=str(uuid.uuid4()),
        user_id=str(TEST_USER_ID),
        org_context=OWNER,
        agent_skills=[
            {
                "id": str(skill.id),
                "slug": skill.slug,
                "name": skill.name,
                **({"config": config} if config else {}),
            }
        ],
    )


async def _refusal(
    db: AsyncSession, skill: Skill, tmp_path: Path, config: dict[str, Any] | None = None
) -> AppError:
    with pytest.raises(AppError) as refused:
        await resolve_runtime_credentials(_context(skill, tmp_path), db=db, cfg=_cfg(skill, config))
    assert refused.value.code == "MARKETPLACE_CREDENTIAL_REQUIRED"
    return refused.value


async def test_a_missing_skill_binding_refuses_with_its_key_requirement(
    db: AsyncSession, tmp_path: Path, scope: None
) -> None:
    skill = _new_skill()
    db.add(skill)
    await db.commit()

    error = await _refusal(db, skill, tmp_path)

    assert error.status == 409
    assert (
        error.message
        == marketplace_credential_required(
            f"missing required credential bindings: {skill.slug}/crm_login"
        ).message
    )
    [item] = requirements.requirements_of(error)
    assert (item["reason"], item["phase"], item["required"], item["fixable_by"]) == (
        "missing",
        "launch",
        True,
        "me",
    )
    assert item["resource"] == {"type": "skill", "id": str(skill.id), "name": "CRM 보고서"}
    assert item["connect"] == {
        "kind": "api_key",
        "credential_id": None,
        "definition_key": None,
        "scope": None,
        "owner_notified": False,
        "owner_has_credential": False,
    }
    assert item["tool_names"] == []
    public = requirements.to_public(item, viewer_user_id=TEST_USER_ID, can_view_config=False)
    assert public["resource"]["id"] == str(skill.id)
    assert "subject_user_id" not in public


def _metric_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("metric=tool_connection_requirement")
    ]


async def test_a_skill_key_refusal_is_counted_once(
    db: AsyncSession, tmp_path: Path, scope: None, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    skill = _new_skill()
    db.add(skill)
    await db.commit()
    await _refusal(db, skill, tmp_path)
    assert _metric_lines(caplog) == [
        "metric=tool_connection_requirement phase=launch reason=missing required=true "
        "resource_type=skill fixable_by=me"
    ]


async def test_a_skill_key_two_agents_wait_for_is_not_counted_while_collecting(
    db: AsyncSession, tmp_path: Path, scope: None, caplog: pytest.LogCaptureFixture
) -> None:
    """The start counts its one wait entry when it opens the wait."""
    caplog.set_level(logging.INFO)
    skill = _new_skill()
    db.add(skill)
    await db.commit()
    collected: list[dict[str, Any]] = []
    with run_resolution.connections_collected(collected):
        await resolve_runtime_credentials(_context(skill, tmp_path), db=db, cfg=_cfg(skill))
        await resolve_runtime_credentials(_context(skill, tmp_path), db=db, cfg=_cfg(skill))
    assert [item["resource"]["type"] for item in collected] == ["skill"]
    assert _metric_lines(caplog) == []


async def test_two_skills_give_one_requirement_each(
    db: AsyncSession, tmp_path: Path, scope: None
) -> None:
    first, second = _new_skill(), _new_skill(name="세금 계산")
    db.add_all([first, second])
    await db.commit()
    ctx = _context(first, tmp_path)
    ctx.descriptors[second.slug] = SkillRuntimeDescriptor(
        second.id, second.slug, second.name, "", tmp_path, tmp_path
    )
    cfg = _cfg(first)
    cfg.agent_skills = [{"id": str(s.id), "slug": s.slug, "name": s.name} for s in (first, second)]
    with pytest.raises(AppError) as refused:
        await resolve_runtime_credentials(ctx, db=db, cfg=cfg)
    names = [item["resource"]["name"] for item in requirements.requirements_of(refused.value)]
    assert sorted(names) == sorted(["CRM 보고서", "세금 계산"])


@pytest.mark.parametrize(
    "flag", ["tool_connection_runtime_enabled", "tool_connection_card_enabled"]
)
async def test_with_a_flag_off_the_refusal_is_todays(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str, scope: None
) -> None:
    monkeypatch.setattr(settings, flag, False)
    skill = _new_skill()
    db.add(skill)
    await db.commit()
    error = await _refusal(db, skill, tmp_path)
    assert requirements.requirements_of(error) == []
    assert "connection" not in (error.details or {})


def _resolving_executor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> list[tuple[uuid.UUID, str]]:
    """The run's graph preparation, as far as its skills: the real credential resolution
    of every skill on the run's config (``cfg.agent_skills``)."""
    seen: list[tuple[uuid.UUID, str]] = []

    async def executor(cfg: Any, payload: Any, **_: Any) -> AsyncGenerator[str, None]:
        ctx = SkillToolContext(
            cfg.thread_id,
            tmp_path,
            tmp_path,
            {
                raw["slug"]: SkillRuntimeDescriptor(
                    uuid.UUID(raw["id"]), raw["slug"], raw["name"], "", tmp_path, tmp_path
                )
                for raw in cfg.agent_skills or ()
            },
            tenant_id=cfg.org_context.tenant_id,
        )
        async with TestSession() as db:
            try:
                await resolve_runtime_credentials(ctx, db=db, cfg=cfg)
            finally:
                seen.append((uuid.UUID(cfg.thread_id), "resolved"))
        yield ""

    monkeypatch.setattr(conversation_run_queue_worker, "execute_agent_stream_langgraph", executor)
    monkeypatch.setattr(conversation_run_queue_worker, "execute_agent_stream", executor)
    return seen


async def _queued_chat(db: AsyncSession, skill: Skill | None = None) -> tuple[uuid.UUID, Skill]:
    conversation_id = await seed_conversation_with_agent()
    skill = await _skill(db, conversation_id, skill)
    await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=OWNER,
        client_request_id=str(uuid.uuid4()),
        source="chat",
        input_payload={"messages": [{"role": "user", "content": "이번 달 CRM 보고서 만들어 줘"}]},
        attachment_ids=[],
        checkpoint_id=None,
        priority=0,
    )
    await db.commit()
    return conversation_id, skill


async def _waits(db: AsyncSession, conversation_id: uuid.UUID) -> list[ToolConnectionWait]:
    return list(
        await db.scalars(
            select(ToolConnectionWait)
            .where(ToolConnectionWait.conversation_id == conversation_id)
            .execution_options(populate_existing=True)
        )
    )


async def _inputs(db: AsyncSession, conversation_id: uuid.UUID) -> list[ConversationRunInput]:
    return list(
        await db.scalars(
            select(ConversationRunInput)
            .where(ConversationRunInput.conversation_id == conversation_id)
            .order_by(ConversationRunInput.created_at)
            .execution_options(populate_existing=True)
        )
    )


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_a_run_failing_for_a_skill_key_keeps_its_card_and_waits(
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    executed: list[Any],  # noqa: F811
) -> None:
    """3-A9: the worker's general failure path keeps the skill requirement and opens the
    chat input's retry wait."""
    conversation_id, skill = await _queued_chat(db)
    seen = _resolving_executor(monkeypatch, tmp_path)

    run_id = await _launch_by_worker(conversation_id)

    run, failed = await _stored(run_id)
    assert seen and (run.status, failed.status) == ("failed", "claimed")
    assert run.error_code == "MARKETPLACE_CREDENTIAL_REQUIRED"
    [stored] = (run.metadata_json or {})[requirements.CONNECTION_KEY]
    assert (stored["reason"], stored["resource"]["type"], stored["connect"]["kind"]) == (
        "missing",
        "skill",
        "api_key",
    )
    assert stored["resource"]["id"] == str(skill.id)
    [wait] = await _waits(db, conversation_id)
    assert (wait.target_kind, wait.status, wait.input_id, wait.source_run_id) == (
        "retry",
        "verifying",
        failed.id,
        run_id,
    )
    assert wait.requirements == [stored]
    snapshot = await _snapshot(conversation_id)
    assert snapshot.failed_physical_run_id == str(run_id)
    assert snapshot.connection is not None
    [shown] = snapshot.connection["requirements"]
    assert shown["resource"] == {"type": "skill", "id": str(skill.id), "name": "CRM 보고서"}
    assert (shown["reason"], shown["fixable_by"], shown["connect"]["kind"]) == (
        "missing",
        "me",
        "api_key",
    )
    assert str(TEST_USER_ID) not in str(snapshot.model_dump(by_alias=True, mode="json"))


async def test_with_the_runtime_flag_off_the_run_fails_as_today(
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    executed: list[Any],  # noqa: F811
) -> None:
    monkeypatch.setattr(settings, "tool_connection_runtime_enabled", False)
    conversation_id, _ = await _queued_chat(db)
    _resolving_executor(monkeypatch, tmp_path)

    run_id = await _launch_by_worker(conversation_id)

    run, _ = await _stored(run_id)
    assert run.status == "failed"
    assert requirements.CONNECTION_KEY not in (run.metadata_json or {})
    assert await _waits(db, conversation_id) == []


def _subagent_needing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, skill: Skill) -> None:
    """The send's subagent, built before the send is accepted, as far as its skill: the real
    key resolution of a child config with ``skill`` (stands in for the child's preparation,
    inside the send's own collecting block)."""

    async def build(agent: Any, *, db: AsyncSession, parent_cfg: Any, **_: Any) -> Any:
        await resolve_runtime_credentials(_context(skill, tmp_path), db=db, cfg=_cfg(skill))
        return [], {}

    monkeypatch.setattr(conversation_agent_context, "build_subagents_config", build)


async def _send(client: AsyncClient, conversation_id: uuid.UUID, *, waits: bool) -> Any:
    client.cookies.set(settings.cookie_name_access, await fixture_access(TEST_USER_ID))
    return await client.post(
        f"/api/conversations/{conversation_id}/ag-ui/runs",
        json={
            "threadId": str(conversation_id),
            "runId": f"skillkey{uuid.uuid4().hex[:8]}",
            "protocolVersion": "1.0",
            "messages": [{"id": "user1", "role": "user", "content": "CRM 보고서 만들어 줘"}],
        },
        headers={
            "Accept": "text/event-stream",
            **({"X-Moldy-Connection-Wait": "1"} if waits else {}),
        },
    )


async def test_a_send_that_waits_takes_a_subagents_missing_key_into_its_wait(
    client: AsyncClient, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-2 with 3-6: the send is kept pending with a wait for the subagent's key, not
    refused, and nothing runs until the key is registered."""
    conversation_id = await seed_conversation_with_agent()
    skill = _new_skill()
    db.add(skill)
    await db.commit()
    _subagent_needing(monkeypatch, tmp_path, skill)

    response = await _send(client, conversation_id, waits=True)

    assert response.status_code == 200, response.text
    [shown] = response.json()["connectionWait"]["requirements"]
    assert shown["resource"] == {"type": "skill", "id": str(skill.id), "name": "CRM 보고서"}
    assert (shown["reason"], shown["connect"]["kind"], shown["fixable_by"]) == (
        "missing",
        "api_key",
        "me",
    )
    [queued] = await _inputs(db, conversation_id)
    [wait] = await _waits(db, conversation_id)
    assert (queued.status, wait.target_kind, wait.input_id) == ("pending", "input", queued.id)
    assert [item["resource"]["id"] for item in wait.requirements] == [str(skill.id)]
    runs = await db.scalars(
        select(ConversationRun).where(ConversationRun.conversation_id == conversation_id)
    )
    assert list(runs) == []


async def test_a_send_without_the_wait_header_keeps_the_key_refusal(
    client: AsyncClient, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An older browser gets the stage-1 refusal with the key requirement; nothing is kept."""
    conversation_id = await seed_conversation_with_agent()
    skill = _new_skill()
    db.add(skill)
    await db.commit()
    _subagent_needing(monkeypatch, tmp_path, skill)

    response = await _send(client, conversation_id, waits=False)

    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "MARKETPLACE_CREDENTIAL_REQUIRED"
    [item] = error["details"]["connection"]["requirements"]
    assert item["resource"]["id"] == str(skill.id)
    assert await _inputs(db, conversation_id) == []
    assert await _waits(db, conversation_id) == []


async def _bound(client: AsyncClient, db: AsyncSession, skill: Skill) -> None:
    response = await client.put(
        f"/api/skills/{skill.id}/credential-bindings/crm_login",
        json={"credential_id": str((await _credential(db)).id)},
    )
    assert response.status_code == 200, response.text


DROPS = {
    "dropped": lambda: OperationalError(
        "select", {}, ConnectionError("server closed the connection")
    ),
    "out_of_step": lambda: asyncpg.InternalClientError(
        "cannot switch to state 12; another operation (2) is in progress"
    ),
}


def _database_drops_while_opening(monkeypatch: pytest.MonkeyPatch, drop: str = "dropped") -> None:
    """The database goes away while a bound key is opened: SQLAlchemy reports the drop, or
    asyncpg read the server's goodbye before the socket closed and is out of step."""

    async def lost(*_: object, **__: object) -> dict[str, Any]:
        raise DROPS[drop]()

    monkeypatch.setattr(credential_requirements, "open_values", lost)


def _transient(item: dict[str, Any], skill: Skill) -> None:
    assert (item["reason"], item["phase"], item["fixable_by"], item["connect"]["kind"]) == (
        "transient",
        "launch",
        "me",
        "none",
    )
    assert item["resource"] == {"type": "skill", "id": str(skill.id), "name": "CRM 보고서"}
    assert not requirements.waitable([item])


@pytest.mark.parametrize("drop", sorted(DROPS))
@pytest.mark.parametrize("cards", [True, False])
@pytest.mark.usefixtures("legacy_skill_policy")
async def test_database_trouble_reading_a_bound_key_is_not_a_missing_key(
    client: AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scope: None,
    cards: bool,
    drop: str,
) -> None:
    """1-3: the key is bound but the database drops while the run opens it. With the
    runtime flags that is transient trouble (503, a ``transient`` requirement), not the
    missing-key card; with them off the refusal is today's."""
    skill = _new_skill()
    db.add(skill)
    await db.commit()
    await _bound(client, db, skill)
    _database_drops_while_opening(monkeypatch, drop)
    monkeypatch.setattr(settings, "tool_connection_runtime_enabled", cards)

    with pytest.raises(AppError) as refused:
        await resolve_runtime_credentials(_context(skill, tmp_path), db=db, cfg=_cfg(skill))

    if cards:
        assert (refused.value.code, refused.value.status) == (
            "CREDENTIAL_TEMPORARILY_UNAVAILABLE",
            503,
        )
        [item] = requirements.requirements_of(refused.value)
        _transient(item, skill)
    else:
        assert refused.value.code == "MARKETPLACE_CREDENTIAL_REQUIRED"
        assert requirements.requirements_of(refused.value) == []


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_a_waiting_send_does_not_wait_for_database_trouble_reading_a_key(
    client: AsyncClient, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-2: transient trouble never waits. The database drops while the send's subagent
    opens its bound key, so the send answers 503 with the transient requirement and keeps
    no input and no wait."""
    conversation_id = await seed_conversation_with_agent()
    skill = _new_skill()
    db.add(skill)
    await db.commit()
    await _bound(client, db, skill)
    _subagent_needing(monkeypatch, tmp_path, skill)
    _database_drops_while_opening(monkeypatch)

    response = await _send(client, conversation_id, waits=True)

    assert response.status_code == 503, response.text
    error = response.json()["error"]
    assert error["code"] == "CREDENTIAL_TEMPORARILY_UNAVAILABLE"
    [item] = error["details"]["connection"]["requirements"]
    _transient(item, skill)
    assert await _inputs(db, conversation_id) == []
    assert await _waits(db, conversation_id) == []


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_a_run_that_cannot_read_a_bound_key_fails_as_temporary_trouble(
    client: AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    executed: list[Any],  # noqa: F811
) -> None:
    """1-5, 2-3: the database drops while the run's graph preparation opens the bound key.
    The run keeps the transient requirement and opens no retry wait: the key card would ask
    for a key that is bound."""
    conversation_id, skill = await _queued_chat(db)
    await _bound(client, db, skill)
    _resolving_executor(monkeypatch, tmp_path)
    _database_drops_while_opening(monkeypatch)

    run_id = await _launch_by_worker(conversation_id)

    run, _ = await _stored(run_id)
    assert (run.status, run.error_code) == ("failed", "CREDENTIAL_TEMPORARILY_UNAVAILABLE")
    [stored] = (run.metadata_json or {})[requirements.CONNECTION_KEY]
    _transient(stored, skill)
    assert await _waits(db, conversation_id) == []


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_saving_the_skill_binding_releases_the_wait_and_retries_the_question_once(
    client: AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flags: list[uuid.UUID],
    executed: list[Any],  # noqa: F811
) -> None:
    """3-A17: the binding save asks for the check, the check releases the wait and submits
    the retry once, and the retried question runs past the skill."""
    conversation_id, skill = await _queued_chat(db)
    seen = _resolving_executor(monkeypatch, tmp_path)
    run_id = await _launch_by_worker(conversation_id)
    _, failed = await _stored(run_id)
    [wait] = await _waits(db, conversation_id)
    await job.check_due_tool_connection_waits()
    [kept] = await _waits(db, conversation_id)
    assert (kept.status, kept.last_outcome) == ("waiting", "unresolved")

    response = await client.put(
        f"/api/skills/{skill.id}/credential-bindings/crm_login",
        json={"credential_id": str((await _credential(db)).id)},
    )

    assert response.status_code == 200
    [asked] = await _waits(db, conversation_id)
    assert asked.status == "verifying"
    await job.check_due_tool_connection_waits()
    [done] = await _waits(db, conversation_id)
    assert (done.id, done.status, done.continuation) == (wait.id, "released", "retry_submitted")
    assert flags == [conversation_id]
    retries = [row for row in await _inputs(db, conversation_id) if row.id != failed.id]
    [retry] = retries
    assert retry.id == done.continuation_input_id
    assert retry.client_request_id == f"agui-retry:{failed.id.hex}"

    retried_run = await _launch_by_worker(conversation_id)

    run, ran = await _stored(retried_run)
    assert ran.id == retry.id
    assert run.status == "completed"
    assert len(seen) == 2
    await job.check_due_tool_connection_waits()
    assert [row.id for row in await _inputs(db, conversation_id)] == [failed.id, retry.id]
    assert [w.status for w in await _waits(db, conversation_id)] == ["released"]


async def _unopenable(db: AsyncSession) -> Credential:
    """An active CRM key of the user whose stored values no longer open."""
    credential = Credential(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        scope="personal",
        definition_key="http_bearer",
        name="CRM key",
        data_encrypted="x",
        key_id="k1",
        status="active",
    )
    db.add(credential)
    await db.commit()
    return credential


@pytest.mark.parametrize("unusable", ["values_do_not_open", "link_names_another_key"])
@pytest.mark.usefixtures("legacy_skill_policy")
async def test_a_binding_the_run_cannot_use_keeps_the_wait_waiting(
    client: AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flags: list[uuid.UUID],
    executed: list[Any],  # noqa: F811
    unusable: str,
) -> None:
    """2-5, 2-3: the saved binding does not give the run its key, so the run would fail
    again and open a new retry wait. The check keeps the wait waiting instead of retrying."""
    conversation_id, skill = await _queued_chat(db)
    _resolving_executor(monkeypatch, tmp_path)
    run_id = await _launch_by_worker(conversation_id)
    _, failed = await _stored(run_id)
    config: dict[str, Any] | None = None
    if unusable == "values_do_not_open":
        credential = await _unopenable(db)
    else:
        credential = await _credential(db)
        config = {"credential_bindings": {"crm_login": str(uuid.uuid4())}}
        link = await db.scalar(select(AgentSkillLink).where(AgentSkillLink.skill_id == skill.id))
        assert link is not None
        link.config = config
        await db.commit()

    response = await client.put(
        f"/api/skills/{skill.id}/credential-bindings/crm_login",
        json={"credential_id": str(credential.id)},
    )
    assert response.status_code == 200
    await _refusal(db, skill, tmp_path, config)
    await job.check_due_tool_connection_waits()

    [kept] = await _waits(db, conversation_id)
    assert (kept.status, kept.last_outcome, kept.continuation_input_id) == (
        "waiting",
        "unresolved",
        None,
    )
    assert [item["resource"]["id"] for item in kept.requirements] == [str(skill.id)]
    assert flags == []
    assert [row.id for row in await _inputs(db, conversation_id)] == [failed.id]


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_a_key_the_run_never_reads_does_not_hold_the_wait(
    client: AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flags: list[uuid.UUID],
    executed: list[Any],  # noqa: F811
) -> None:
    """2-5: a required key the skill takes from its settings (``injection`` config) is not
    one the run resolves, so binding the CRM login alone releases the wait, and the
    retried question runs."""
    region = {
        "key": "region",
        "definition_key": "http_bearer",
        "required": True,
        "label": "Region",
        "fields": ["token"],
        "injection": "config",
        "scope": "user",
    }
    conversation_id, skill = await _queued_chat(db, _new_skill("CRM 보고서", region))
    seen = _resolving_executor(monkeypatch, tmp_path)
    run_id = await _launch_by_worker(conversation_id)
    _, failed = await _stored(run_id)

    response = await client.put(
        f"/api/skills/{skill.id}/credential-bindings/crm_login",
        json={"credential_id": str((await _credential(db)).id)},
    )
    assert response.status_code == 200
    await job.check_due_tool_connection_waits()

    [done] = await _waits(db, conversation_id)
    assert (done.status, done.continuation) == ("released", "retry_submitted")
    assert flags == [conversation_id]
    retried_run = await _launch_by_worker(conversation_id)
    run, ran = await _stored(retried_run)
    assert (ran.id, run.status) == (done.continuation_input_id, "completed")
    assert len(seen) == 2
    assert failed.id != ran.id


@pytest.mark.parametrize("drop", sorted(DROPS))
@pytest.mark.usefixtures("legacy_skill_policy")
async def test_an_outage_while_opening_the_key_checks_again_later(
    client: AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flags: list[uuid.UUID],
    executed: list[Any],  # noqa: F811
    drop: str,
) -> None:
    """2-5: the database drops while the check opens the saved key. That is transient
    trouble, not a missing key: the wait stays verifying with ``transient_streak`` 1 and is
    checked again later, and once the key opens the question is retried once."""
    conversation_id, skill = await _queued_chat(db)
    _resolving_executor(monkeypatch, tmp_path)
    run_id = await _launch_by_worker(conversation_id)
    _, failed = await _stored(run_id)
    opened = credential_requirements.open_values
    _database_drops_while_opening(monkeypatch, drop)
    response = await client.put(
        f"/api/skills/{skill.id}/credential-bindings/crm_login",
        json={"credential_id": str((await _credential(db)).id)},
    )
    assert response.status_code == 200
    await job.check_due_tool_connection_waits()

    [once] = await _waits(db, conversation_id)
    assert (once.status, once.transient_streak, once.last_outcome) == ("verifying", 1, None)
    assert flags == []
    assert [row.id for row in await _inputs(db, conversation_id)] == [failed.id]

    monkeypatch.setattr(credential_requirements, "open_values", opened)
    await _make_due(db, once)
    await job.check_due_tool_connection_waits()

    [done] = await _waits(db, conversation_id)
    assert (done.id, done.status, done.continuation) == (once.id, "released", "retry_submitted")
    assert flags == [conversation_id]


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_the_run_keys_name_the_key_this_agents_run_uses(
    client: AsyncClient, db: AsyncSession
) -> None:
    """C08, 3-A17: the card judges a skill's keys the way the agent's run resolves them: the
    saved default key, a key the agent pins for the skill instead, and a required key the
    run never reads (``injection`` config) all answer as the run does."""
    region = {
        "key": "region",
        "definition_key": "http_bearer",
        "required": True,
        "label": "Region",
        "fields": ["token"],
        "injection": "config",
        "scope": "user",
    }
    conversation_id, skill = await _queued_chat(db, _new_skill("CRM 보고서", region))
    conversation = await db.get_one(Conversation, conversation_id)
    url = f"/api/agents/{conversation.agent_id}/skills/{skill.id}/run-keys"

    async def keys() -> tuple[bool, list[tuple[str, str | None, str | None]]]:
        response = await client.get(url)
        assert response.status_code == 200, response.text
        body = response.json()
        return body["ready"], [
            (key["requirement_key"], key["source"], key["credential_id"]) for key in body["keys"]
        ]

    assert await keys() == (False, [("crm_login", None, None)])

    default = await _credential(db)
    saved = await client.put(
        f"/api/skills/{skill.id}/credential-bindings/crm_login",
        json={"credential_id": str(default.id)},
    )
    assert saved.status_code == 200, saved.text
    assert await keys() == (True, [("crm_login", "skill", str(default.id))])

    link = await db.scalar(select(AgentSkillLink).where(AgentSkillLink.skill_id == skill.id))
    assert link is not None
    link.config = {"credential_bindings": {"crm_login": str(uuid.uuid4())}}
    await db.commit()
    assert await keys() == (False, [("crm_login", "agent", None)])

    pinned = await _credential(db)
    link = await db.scalar(select(AgentSkillLink).where(AgentSkillLink.skill_id == skill.id))
    assert link is not None
    link.config = {"credential_bindings": {"crm_login": str(pinned.id)}}
    await db.commit()
    assert await keys() == (True, [("crm_login", "agent", str(pinned.id))])


async def test_the_run_keys_of_a_skill_the_agent_does_not_link_are_not_found(
    client: AsyncClient, db: AsyncSession
) -> None:
    conversation_id, _ = await _queued_chat(db)
    conversation = await db.get_one(Conversation, conversation_id)
    other = _new_skill("다른 스킬")
    db.add(other)
    await db.commit()
    response = await client.get(f"/api/agents/{conversation.agent_id}/skills/{other.id}/run-keys")
    assert response.status_code == 404, response.text
