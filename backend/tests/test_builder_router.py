"""Tests for app.routers.builder — Builder v2 API endpoints."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.models.builder_session import BuilderSession
from app.models.model import Model
from app.models.user import User
from app.schemas.builder import BuilderStatus
from app.services.builder_agent_finalization import confirm_build
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
    unit_context,
)
from tests.conftest import TEST_USER_ID


async def _seed(db: AsyncSession, *, with_model: bool = True) -> None:
    """Create a scoped user with an optional model for finalization."""
    user = User(id=TEST_USER_ID, email="test@test.com", name="Test")
    db.add(user)
    if with_model:
        db.add(
            Model(provider="openai", model_name="gpt-4o", display_name="GPT-4o", is_default=True)
        )
    await db.flush()
    await ensure_unit_scope(db, CurrentUser(id=user.id, email=user.email, name=user.name))
    await db.commit()


@pytest.mark.asyncio
async def test_start_build(client: AsyncClient, db: AsyncSession):
    await _seed(db)

    resp = await client.post("/api/builder", json={"user_request": "날씨 봇 만들어줘"})
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "building"
    assert body["has_room_return"] is False
    assert body["user_request"] == "날씨 봇 만들어줘"
    assert body["id"] is not None


@pytest.mark.asyncio
async def test_start_build_empty_request(client: AsyncClient):
    resp = await client.post("/api/builder", json={"user_request": ""})
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_start_build_replays_a_lost_response(client: AsyncClient, db: AsyncSession):
    await _seed(db)
    payload = {"user_request": "Build a private assistant", "client_request_id": str(uuid.uuid4())}
    initial = await client.post("/api/builder", json=payload)
    retried = await client.post("/api/builder", json=payload)
    assert initial.status_code == retried.status_code == 201
    assert initial.json()["id"] == retried.json()["id"]

    changed = await client.post("/api/builder", json={**payload, "user_request": "Another prompt"})
    assert changed.status_code == 409
    assert changed.json()["error"]["code"] == "BUILDER_REQUEST_CONFLICT"


@pytest.mark.asyncio
async def test_bind_existing_builder_once_and_keep_it_out_of_general_chat(
    client: AsyncClient, db: AsyncSession
) -> None:
    from sqlalchemy import select

    from app.models.agent import AGENT_RUNTIME_PROFILE_BUILDER, Agent
    from app.models.conversation import AGENT_BUILDER_SOURCE, Conversation

    await _seed(db)
    created = await client.post(
        "/api/builder",
        json={"user_request": "Build an agent", "client_request_id": str(uuid.uuid4())},
    )
    assert created.status_code == 201
    session_id = created.json()["id"]
    assert created.json()["conversation_id"] is None
    for _ in range(2):
        bound = await client.put(f"/api/builder/{session_id}/conversation")
        assert bound.status_code == 200, bound.text
        assert bound.json()["conversation_id"] == session_id

    binding = await db.get(Conversation, uuid.UUID(session_id))
    assert binding is not None and binding.source == AGENT_BUILDER_SOURCE
    assert list(
        await db.scalars(
            select(Agent.id).where(Agent.runtime_profile == AGENT_RUNTIME_PROFILE_BUILDER)
        )
    ) == [binding.agent_id]
    assert (await client.get(f"/api/conversations/{session_id}")).status_code == 404
    assert (await client.post(f"/api/conversations/{session_id}/share")).status_code == 404
    assert (
        await client.get(f"/api/conversations/{session_id}/messages?view=export")
    ).status_code == 404
    old_write = await client.post(
        f"/api/builder/{session_id}/messages", json={"content": "A second request"}
    )
    assert old_write.status_code == 404


@pytest.mark.asyncio
async def test_get_session(client: AsyncClient, db: AsyncSession):
    await _seed(db)

    create_resp = await client.post("/api/builder", json={"user_request": "검색 에이전트"})
    session_id = create_resp.json()["id"]

    resp = await client.get(f"/api/builder/{session_id}")
    assert resp.status_code == 200
    assert resp.json()["user_request"] == "검색 에이전트"


@pytest.mark.asyncio
async def test_get_session_not_found(client: AsyncClient):
    fake_id = str(uuid.uuid4())
    resp = await client.get(f"/api/builder/{fake_id}")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "SESSION_NOT_FOUND"


@pytest.mark.asyncio
async def test_confirm_build(db: AsyncSession) -> None:
    await _seed(db)
    session = BuilderSession(
        user_id=TEST_USER_ID,
        user_request="날씨 봇",
        status=BuilderStatus.PREVIEW,
        draft_config={
            "name": "Weather Bot",
            "name_ko": "날씨 봇",
            "description": "날씨를 알려주는 봇",
            "system_prompt": "You are a weather bot.",
            "tools": [],
            "middlewares": [],
            "model_name": "GPT-4o",
        },
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(session)
    await db.commit()
    context = unit_context(TEST_USER_ID)
    agent = await confirm_build(db, session.id, context)
    repeated = await confirm_build(db, session.id, context)
    assert repeated.id == agent.id
    assert agent.name == "날씨 봇" and agent.system_prompt == "You are a weather bot."
    assert session.status == BuilderStatus.COMPLETED and session.agent_id == agent.id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "draft", "model", "status", "code"),
    [
        (BuilderStatus.BUILDING, {"name": "Bot"}, True, 422, "SESSION_NOT_PREVIEW"),
        (BuilderStatus.COMPLETED, {"name": "Bot"}, True, 422, "SESSION_NOT_PREVIEW"),
        (BuilderStatus.CONFIRMING, {"name": "Bot"}, True, 409, "SESSION_CONFIRMING"),
        (BuilderStatus.PREVIEW, None, True, 422, "NO_DRAFT_CONFIG"),
        (
            BuilderStatus.PREVIEW,
            {"name": "Bot", "model_name": "missing"},
            False,
            422,
            "MODEL_NOT_FOUND",
        ),
    ],
)
async def test_confirm_refuses_an_unbuildable_session(
    db: AsyncSession, state: BuilderStatus, draft: dict | None, model: bool, status: int, code: str
) -> None:
    await _seed(db, with_model=model)
    session = BuilderSession(
        user_id=TEST_USER_ID,
        user_request="test",
        status=state,
        draft_config=draft,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(session)
    await db.commit()
    with pytest.raises(AppError) as caught:
        await confirm_build(db, session.id, unit_context(TEST_USER_ID))
    assert (caught.value.status, caught.value.code) == (status, code)
    assert session.agent_id is None


@pytest.mark.asyncio
async def test_confirm_not_found(db: AsyncSession) -> None:
    await _seed(db)
    with pytest.raises(AppError) as caught:
        await confirm_build(db, uuid.uuid4(), unit_context(TEST_USER_ID))
    assert (caught.value.status, caught.value.code) == (404, "SESSION_NOT_FOUND")


BUILDER_OUTFIT = (
    '{"tint": "#197DA4", "shape": "chubby", "top": "antenna", "head": "mailcap",'
    ' "face": "monocle", "neck": "bell", "hand": "leaf-coaster"}'
)


async def _avatar_session(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> str:
    from app.config import settings

    monkeypatch.setattr(settings, "agent_image_dir", str(tmp_path))
    await _seed(db)
    created = await client.post("/api/builder", json={"user_request": "아바타 빌더"})
    assert created.status_code == 201, created.text
    return created.json()["id"]


async def _put_avatar(
    client: AsyncClient,
    session_id: str,
    card_id: str,
    revision: object,
    *,
    appearance: str = BUILDER_OUTFIT,
    body: bytes | None = None,
):
    from tests.agent_avatar_support import builder_fields, png_bytes

    fields = builder_fields(card_id, 1, appearance)
    fields["proposal_revision"] = str(revision)
    return await client.put(
        f"/api/builder/{session_id}/avatar",
        data=fields,
        files={"file": ("avatar.png", body if body is not None else png_bytes(), "image/png")},
    )


@pytest.mark.asyncio
async def test_builder_avatar_upload_keeps_one_file_per_card_revision(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path
):
    import json

    from tests.agent_avatar_support import png_bytes

    session_id = await _avatar_session(client, db, monkeypatch, tmp_path)
    card = str(uuid.uuid4())
    first = await _put_avatar(client, session_id, card.upper(), 1)
    assert first.status_code == 200, first.text
    assert first.headers["cache-control"] == "private, no-store"
    assert first.json() == {"upload_id": f"{card}-r1", "capture_version": 1}
    folder = tmp_path / "_builder" / session_id
    stored = (folder / f"{card}-r1.png").read_bytes()
    record = json.loads((folder / f"{card}-r1.json").read_text())
    assert record["capture_version"] == 1 and record["appearance"]["tint"] == "#197da4"

    resent = await _put_avatar(client, session_id, card, 1)
    assert resent.json() == first.json()
    assert (folder / f"{card}-r1.png").read_bytes() == stored

    other_outfit = BUILDER_OUTFIT.replace("chubby", "mini")
    clash = await _put_avatar(client, session_id, card, 1, appearance=other_outfit)
    assert clash.status_code == 409
    assert (folder / f"{card}-r1.json").read_text() == json.dumps(
        record, sort_keys=True, ensure_ascii=False
    )

    revised = await _put_avatar(
        client, session_id, card, 2, appearance=other_outfit, body=png_bytes(color=(9, 9, 9))
    )
    assert revised.status_code == 200 and revised.json()["upload_id"] == f"{card}-r2"
    assert (folder / f"{card}-r2.png").read_bytes() != stored
    assert sorted(path.name for path in folder.iterdir()) == [
        f"{card}-r1.json",
        f"{card}-r1.png",
        f"{card}-r2.json",
        f"{card}-r2.png",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "status"),
    [
        ("not_png", 422),
        ("small", 422),
        ("translucent", 422),
        ("large", 413),
        ("unknown_item", 422),
        ("extra_slot", 422),
        ("card_not_uuid", 422),
        ("revision_zero", 422),
        ("future_capture", 422),
    ],
)
async def test_builder_avatar_upload_rejects_bad_requests(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    case: str,
    status: int,
):
    from tests.agent_avatar_support import builder_fields, png_bytes

    session_id = await _avatar_session(client, db, monkeypatch, tmp_path)
    bodies = {
        "not_png": b"GIF89a" + b"\0" * 64,
        "small": png_bytes((511, 512)),
        "translucent": png_bytes(mode="RGBA", color=(1, 2, 3, 0)),
        "large": png_bytes() + b"\0" * (2 * 1024 * 1024),
    }
    appearance = {
        "unknown_item": BUILDER_OUTFIT.replace("antenna", "rocket"),
        "extra_slot": BUILDER_OUTFIT.replace("}", ', "expression": "wink"}'),
    }.get(case, BUILDER_OUTFIT)
    fields = builder_fields(
        "card-1" if case == "card_not_uuid" else str(uuid.uuid4()),
        0 if case == "revision_zero" else 1,
        appearance,
        capture_version=99 if case == "future_capture" else 1,
    )
    response = await client.put(
        f"/api/builder/{session_id}/avatar",
        data=fields,
        files={"file": ("avatar.png", bodies.get(case, png_bytes()), "image/png")},
    )
    assert response.status_code == status, response.text
    folder = tmp_path / "_builder" / session_id
    assert not folder.exists() or list(folder.iterdir()) == []


@pytest.mark.asyncio
async def test_builder_avatar_upload_is_owner_only_and_can_be_switched_off(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path
):
    from app.config import settings

    session_id = await _avatar_session(client, db, monkeypatch, tmp_path)
    missing = await _put_avatar(client, str(uuid.uuid4()), str(uuid.uuid4()), 1)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "SESSION_NOT_FOUND"
    monkeypatch.setattr(settings, "agent_avatar_upload_enabled", False)
    disabled = await _put_avatar(client, session_id, str(uuid.uuid4()), 1)
    assert disabled.status_code == 503
    assert disabled.json()["error"]["code"] == "AVATAR_UPLOAD_DISABLED"
    assert not (tmp_path / "_builder" / session_id).exists()


def _race_builder_uploads(directory: Path, pause_at: int) -> tuple[list[str], str, bytes]:
    import os
    import threading

    from app.exceptions import ConflictError
    from app.services import agent_avatar_upload

    real_replace, real_link = Path.replace, os.link
    first_thread: list[int] = []
    steps: list[int] = [0]
    paused, released = threading.Event(), threading.Event()
    outcomes: dict[str, str] = {}

    def gate() -> None:
        if threading.get_ident() not in first_thread:
            return
        steps[0] += 1
        if steps[0] == pause_at:
            paused.set()
            released.wait(5)

    def replace(self: Path, target: str | Path) -> Path:
        gate()
        return real_replace(self, target)

    def link(source: str | Path, target: str | Path, *args: object, **kwargs: object) -> None:
        gate()
        real_link(source, target, *args, **kwargs)  # type: ignore[arg-type]

    def store(label: str) -> None:
        record = f'{{"outfit": "{label}"}}'
        try:
            agent_avatar_upload._store_builder_upload(directory, "card-r1", label.encode(), record)
            outcomes[label] = "stored"
        except ConflictError:
            outcomes[label] = "conflict"

    def first() -> None:
        first_thread.append(threading.get_ident())
        store("A")
        paused.set()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Path, "replace", replace)
        patch.setattr(os, "link", link)
        worker = threading.Thread(target=first)
        worker.start()
        paused.wait(5)
        store("B")
        released.set()
        worker.join(5)
    record = (directory / "card-r1.json").read_text(encoding="utf-8")
    image = (directory / "card-r1.png").read_bytes()
    return [outcomes["A"], outcomes["B"]], record, image


@pytest.mark.parametrize("pause_at", [1, 2, 3])
def test_racing_builder_uploads_keep_the_image_and_record_from_one_request(
    tmp_path: Path, pause_at: int
):
    outcomes, record, image = _race_builder_uploads(tmp_path / "session", pause_at)
    winner = image.decode()
    assert record == f'{{"outfit": "{winner}"}}'
    assert sorted(outcomes) == ["conflict", "stored"]
    assert outcomes[["A", "B"].index(winner)] == "stored"
