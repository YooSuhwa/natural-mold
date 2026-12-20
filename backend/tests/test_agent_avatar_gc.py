from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.agent import Agent
from app.models.builder_session import BuilderSession
from app.services import agent_avatar_gc
from app.services.image_preview import preview_file_name
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession, make_model

NOW = datetime(2030, 3, 1, 12, tzinfo=UTC)
OLD = NOW - timedelta(days=2)
FRESH = NOW - timedelta(hours=1)
OTHER_TENANT = UUID("7a9c2a52-4f43-4d8b-9b0e-2b8d1f4c6a01")
OTHER_ORG = UUID("7a9c2a52-4f43-4d8b-9b0e-2b8d1f4c6a02")
OTHER_USER = UUID("7a9c2a52-4f43-4d8b-9b0e-2b8d1f4c6a03")


def _file(path: Path, when: datetime, body: bytes = b"png") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    os.utime(path, (when.timestamp(), when.timestamp()))
    return path


def _touch_dir(path: Path, when: datetime) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    os.utime(path, (when.timestamp(), when.timestamp()))
    return path


def _render(folder: Path, when: datetime) -> Path:
    return _file(folder / f"render-{uuid4()}.png", when)


def _agent(
    model: UUID, tenant: UUID, org: UUID, user: UUID, image: Path, previous: Path | None
) -> Agent:
    return Agent(
        id=uuid4(),
        model_id=model,
        tenant_id=tenant,
        org_id=org,
        user_id=user,
        name="Avatar",
        system_prompt="p",
        image_path=str(image),
        previous_image_path=str(previous) if previous else None,
        image_source="3d",
    )


def _session(tenant: UUID, org: UUID, user: UUID, status: str, age: timedelta) -> BuilderSession:
    return BuilderSession(
        id=uuid4(),
        tenant_id=tenant,
        org_id=org,
        user_id=user,
        user_request="r",
        status=status,
        updated_at=(NOW - age).replace(tzinfo=None),
    )


def _tree(root: Path) -> set[str]:
    return {path.relative_to(root).as_posix() for path in root.rglob("*")}


@pytest.fixture
def images(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "agents"
    monkeypatch.setattr(settings, "agent_image_dir", str(root))
    monkeypatch.setattr(agent_avatar_gc, "async_session", TestSession)
    return root


async def test_gc_keeps_referenced_and_recent_files_and_is_repeatable(
    db: AsyncSession, images: Path
) -> None:
    from app.dependencies import CurrentUser
    from tests.authz.unit_scope_fixture import ensure_unit_scope

    await ensure_unit_scope(db, CurrentUser(id=TEST_USER_ID, email="t@t.io", name="T"))
    mine_id = uuid4()
    mine = images / str(mine_id)
    current, previous = _render(mine, OLD), _render(mine, OLD)
    stray_old, stray_fresh = _render(mine, OLD), _render(mine, FRESH)
    legacy = _file(mine / "avatar.png", OLD)
    upload_old = _file(mine / f".upload-{uuid4()}.tmp", OLD)
    upload_fresh = _file(mine / f".upload-{uuid4()}.tmp", FRESH)
    unknown_temp = _file(mine / ".upload-notes.tmp", OLD)
    builder_old = _file(mine / f".builder-{uuid4()}.tmp", OLD)
    builder_fresh = _file(mine / f".builder-{uuid4()}.tmp", FRESH)
    cache = f"agent-{mine_id}"
    kept_preview = _file(mine / ".previews" / preview_file_name(current, cache), OLD)
    stale_preview = _file(mine / ".previews" / f"{cache}.000000000000000000000000.webp", OLD)
    fresh_preview = _file(mine / ".previews" / f"{cache}.111111111111111111111111.webp", FRESH)
    model = (await make_model(db)).id
    agent = _agent(model, TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID, current, previous)
    agent.id = mine_id

    theirs_id = uuid4()
    theirs_image = _render(images / str(theirs_id), OLD)
    theirs = _agent(model, OTHER_TENANT, OTHER_ORG, OTHER_USER, theirs_image, None)
    theirs.id = theirs_id
    nobody = _render(images / str(uuid4()), OLD)

    done = _session(TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID, "completed", timedelta(days=8))
    failed = _session(TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID, "failed", timedelta(days=8))
    recent = _session(TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID, "completed", timedelta(days=1))
    waiting = _session(TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID, "preview", timedelta(days=30))
    other_building = _session(OTHER_TENANT, OTHER_ORG, OTHER_USER, "building", timedelta(days=30))
    db.add_all([agent, theirs, done, failed, recent, waiting, other_building])
    await db.commit()
    builder = images / "_builder"
    for session in (done, failed, recent, waiting, other_building):
        _file(builder / str(session.id) / "card-r1.png", OLD)
    orphan_old = builder / str(uuid4())
    _file(orphan_old / "card-r1.png", OLD)
    _touch_dir(orphan_old, OLD)
    orphan_fresh = builder / str(uuid4())
    _file(orphan_fresh / "card-r1.png", FRESH)
    _touch_dir(orphan_fresh, FRESH)
    not_a_session = _touch_dir(builder / "scratch", OLD)
    for session in (done, failed, recent, waiting, other_building):
        _touch_dir(builder / str(session.id), OLD)

    removed = await agent_avatar_gc.run_agent_avatar_gc(now=NOW)
    after_first = _tree(images)
    assert removed == 7
    for gone in (
        stray_old,
        upload_old,
        builder_old,
        stale_preview,
        builder / str(done.id),
        builder / str(failed.id),
    ):
        assert not gone.exists(), gone
    assert not orphan_old.exists()
    for kept in (
        current,
        previous,
        stray_fresh,
        upload_fresh,
        builder_fresh,
        unknown_temp,
        legacy,
        kept_preview,
        fresh_preview,
        theirs_image,
        nobody,
        builder / str(recent.id),
        builder / str(waiting.id),
        builder / str(other_building.id),
        orphan_fresh,
        not_a_session,
    ):
        assert kept.exists(), kept

    assert await agent_avatar_gc.run_agent_avatar_gc(now=NOW) == 0
    assert _tree(images) == after_first


async def test_gc_never_reads_one_company_through_another_companys_session(
    db: AsyncSession, images: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[UUID] = []
    swept: dict[UUID, set[UUID]] = {}
    cleared: dict[UUID, set[UUID]] = {}
    real = agent_avatar_gc._sweep_company
    real_sweep_dir = agent_avatar_gc._sweep_agent_dir
    real_remove_dir = agent_avatar_gc._remove_builder_dir

    async def recording(tenant_id: UUID, now: datetime) -> int:
        seen.append(tenant_id)
        swept.setdefault(tenant_id, set())
        cleared.setdefault(tenant_id, set())
        return await real(tenant_id, now)

    def sweep_dir(
        agent_id: UUID, image_path: str | None, previous: str | None, cutoff: datetime
    ) -> int:
        swept[seen[-1]].add(agent_id)
        return real_sweep_dir(agent_id, image_path, previous, cutoff)

    def remove_dir(session_id: UUID) -> int:
        cleared[seen[-1]].add(session_id)
        return real_remove_dir(session_id)

    monkeypatch.setattr(agent_avatar_gc, "_sweep_company", recording)
    monkeypatch.setattr(agent_avatar_gc, "_sweep_agent_dir", sweep_dir)
    monkeypatch.setattr(agent_avatar_gc, "_remove_builder_dir", remove_dir)
    model = (await make_model(db)).id
    mine = _agent(
        model, TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID, _render(images / "a", OLD), None
    )
    theirs = _agent(model, OTHER_TENANT, OTHER_ORG, OTHER_USER, _render(images / "b", OLD), None)
    my_done = _session(TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID, "completed", timedelta(days=8))
    their_done = _session(OTHER_TENANT, OTHER_ORG, OTHER_USER, "completed", timedelta(days=8))
    db.add_all([mine, theirs, my_done, their_done])
    await db.commit()
    await agent_avatar_gc.run_agent_avatar_gc(now=NOW)
    assert sorted(seen) == sorted({TEST_TENANT_ID, OTHER_TENANT})
    assert swept == {TEST_TENANT_ID: {mine.id}, OTHER_TENANT: {theirs.id}}
    assert cleared == {TEST_TENANT_ID: {my_done.id}, OTHER_TENANT: {their_done.id}}


_TEMP_UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"


@pytest.mark.parametrize(
    ("name", "sweepable"),
    [
        (f".upload-{_TEMP_UUID}.tmp", True),
        (f"render-{_TEMP_UUID}.png", True),
        (f"keep.upload-{_TEMP_UUID}.tmp", False),
        (f".upload-{_TEMP_UUID}.tmp.png", False),
        (f".upload-{_TEMP_UUID.upper()}.tmp", False),
        (f".upload-{_TEMP_UUID}.tmpx", False),
        (f".card-r1-{_TEMP_UUID}.png.tmp", False),
        (f".card-r1-{_TEMP_UUID}.json.tmp", False),
        (f".builder-{_TEMP_UUID}.tmp", True),
        (f"keep.builder-{_TEMP_UUID}.tmp", False),
        (f".builder-{_TEMP_UUID}.tmp.png", False),
        (f".builder-{_TEMP_UUID.upper()}.tmp", False),
    ],
)
def test_gc_sweeps_only_whole_server_made_temp_names(name: str, sweepable: bool) -> None:
    assert agent_avatar_gc._sweepable(name) is sweepable
