"""The same message can expose different profile metadata to each current viewer."""

from collections.abc import Iterable
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.runtime import get_authz
from app.config import settings
from app.exceptions import NotFoundError
from app.models.user import User
from app.services.room_author_avatars import read_room_avatar
from app.services.room_authors import load_room_authors
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.h01_support import acting_as
from tests.rooms.direct_work_fixture import make_direct_work


async def test_roster_resolves_duplicate_current_names_and_the_viewers_own_post(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    work = await make_direct_work(db, agent_count=2)
    owner = await db.get_one(User, work.actor.user_id)
    owner.display_name = "민지"
    for agent in work.agents:
        agent.name = "조사"
    await db.flush()

    directory = await load_room_authors(
        db, work.actor, work.room, work.authz, posted_names=["과거 이름"]
    )
    agents = [item for item in directory.roster if item.kind == "agent"]
    assert len(agents) == 2
    assert {item.display_name for item in agents} == {"조사"}
    assert {item.owner_display_name for item in agents} == {"민지"}
    assert all(item.can_request and not item.is_self for item in agents)
    assert len({item.public_suffix for item in agents}) == 2
    row = directory.author("user", owner.id, posted_name="과거 이름")
    assert row.is_self and row.display_name == "과거 이름"
    assert row.current_display_name == "민지"
    assert directory.author("agent", uuid4()).model_dump(exclude_none=True, by_alias=True) == {
        "v": 1,
        "kind": "anonymous",
        "isSelf": False,
    }
    assert directory.author("agent", None).kind == "unverified"
    assert directory.author("system", uuid4()).id is None


async def test_author_avatar_checks_current_membership_and_reads_only_its_profile(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = await make_direct_work(db)
    user = await db.get_one(User, work.actor.user_id)
    image = tmp_path / str(user.id) / "avatar.webp"
    image.parent.mkdir()
    Image.new("RGB", (512, 256)).save(image, "WEBP")
    monkeypatch.setattr(settings, "user_avatar_dir", str(tmp_path))
    user.avatar_image_path = str(image)
    user.avatar_mode = "image"
    await db.flush()
    body, mime = await read_room_avatar(db, work.actor, work.room, work.authz, "user", user.id)
    assert mime == "image/webp"
    with Image.open(BytesIO(body)) as preview:
        assert preview.size == (160, 80)
    with pytest.raises(NotFoundError):
        await read_room_avatar(db, work.actor, work.room, work.authz, "user", uuid4())


async def test_current_policy_rechecks_posting_time_names_and_old_avatar_links(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.organization import Tenant
    from app.schemas.conversation_gate import (
        SETTINGS_KEY,
        WEB_PUBLISHED_KEY,
        ConversationGateConfig,
    )
    from app.services.rooms_participants import participants

    work = await make_direct_work(db)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    user = await db.get_one(User, work.actor.user_id)
    private_label = "member987@example.com"
    user.display_name = private_label
    user.avatar_mode, user.avatar_image_path = "image", "local-profile"
    tenant = await db.get_one(Tenant, work.actor.tenant_id)
    tenant.settings = {
        **tenant.settings,
        WEB_PUBLISHED_KEY: True,
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce", prohibit_original=True).model_dump(
            mode="json"
        ),
    }
    await db.commit()
    directory = await load_room_authors(
        db, work.actor, work.room, work.authz, posted_names=[private_label]
    )
    author = directory.author("user", user.id, posted_name=private_label)
    assert private_label not in author.model_dump_json()
    assert author.avatar_ref is None
    management = await participants(db, work.actor, work.room, work.authz)
    assert private_label not in management.model_dump_json()
    with pytest.raises(NotFoundError):
        await read_room_avatar(db, work.actor, work.room, work.authz, "user", user.id)


async def test_room_avatar_http_returns_the_documented_private_image_to_a_member(
    client: AsyncClient,
    db: AsyncSession,
    test_app: FastAPI,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr(settings, "user_avatar_dir", str(tmp_path))
    work = await make_direct_work(db)
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: work.authz)
    for user_id in (work.actor.user_id, OTHER_USER_ID):
        user = await db.get_one(User, user_id)
        path = tmp_path / str(user_id) / "avatar.webp"
        path.parent.mkdir()
        Image.new("RGB", (320, 160)).save(path, "WEBP")
        user.avatar_image_path = str(path)
        user.avatar_mode = "image"
    await db.commit()

    base = f"/api/rooms/{work.room.id}/authors"
    roster = await client.get(base)
    assert roster.status_code == 200 and roster.headers["cache-control"] == "private, no-store"
    own = next(person for person in roster.json()["participants"] if person["isSelf"])
    avatar = await client.get(own["avatarRef"])
    assert avatar.status_code == 200 and avatar.headers["content-type"] == "image/webp"
    assert avatar.headers["cache-control"] == "private, no-store"
    assert avatar.headers["x-content-type-options"] == "nosniff"
    with Image.open(BytesIO(avatar.content)) as preview:
        assert preview.format == "WEBP" and preview.size == (160, 80)

    for member_id in (OTHER_USER_ID, uuid4()):
        hidden = await client.get(f"{base}/user/{member_id}/avatar")
        assert hidden.status_code == 404 and hidden.json()["error"]["code"] == "ROOM_NOT_FOUND"
    with acting_as(test_app, OTHER_USER_ID):
        assert (await client.get(base)).status_code == 404
        assert (await client.get(own["avatarRef"])).status_code == 404


async def test_names_with_private_storage_references_stay_hidden_when_detection_is_off(
    db: AsyncSession,
) -> None:
    work = await make_direct_work(db)
    work.agents[0].name = "model/.moldy-offload/id"
    await db.commit()
    directory = await load_room_authors(db, work.actor, work.room, work.authz)
    assert directory.author("agent", work.agents[0].id).kind == "anonymous"
    assert all(participant.id != work.agents[0].id for participant in directory.roster)


@pytest.mark.parametrize("change", ["name", "policy"])
async def test_standalone_author_read_detects_change_during_inspection(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from app.conversation_gate.decisions import GateReason, GateRejected
    from app.conversation_gate.policy import GatePolicy
    from app.models.organization import Tenant
    from app.services import room_authors
    from app.services.tenants.versioning import bump_timestamp

    work = await make_direct_work(db)
    inspect = room_authors.inspect_display_names

    async def concurrent_update(policy: GatePolicy, names: Iterable[str]) -> dict[str, str | None]:
        assert not db.in_transaction()
        async with AsyncSession(bind=db.bind) as editor:
            if change == "name":
                owner = await editor.get_one(User, work.actor.user_id)
                owner.display_name = "Changed while checking"
            else:
                tenant = await editor.get_one(Tenant, work.actor.tenant_id)
                tenant.updated_at = bump_timestamp(tenant.updated_at)
            await editor.commit()
        return await inspect(policy, names)

    monkeypatch.setattr(room_authors, "inspect_display_names", concurrent_update)
    with pytest.raises(GateRejected) as rejected:
        await load_room_authors(db, work.actor, work.room, work.authz)
    assert rejected.value.reason == GateReason.STALE_POLICY


@pytest.mark.parametrize("complete_collision", [False, True])
async def test_matching_author_suffix_prefixes_remain_distinct_and_stable(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, complete_collision: bool
) -> None:
    from app.services import room_authors

    work = await make_direct_work(db, agent_count=2)
    for agent in work.agents:
        agent.name = "공동 담당"
    await db.commit()

    def shared_prefix(_: UUID, name: str) -> UUID:
        suffix = 0 if complete_collision else int(name.endswith(str(work.agents[0].id)))
        return UUID(hex="12345678" + f"{suffix:04x}" + "0" * 20)

    monkeypatch.setattr(room_authors, "uuid5", shared_prefix)
    first = await load_room_authors(db, work.actor, work.room, work.authz)
    second = await load_room_authors(db, work.actor, work.room, work.authz)
    agents = [entry for entry in first.roster if entry.kind == "agent"]
    assert len({entry.public_suffix for entry in agents}) == 2
    assert agents == [entry for entry in second.roster if entry.kind == "agent"]
