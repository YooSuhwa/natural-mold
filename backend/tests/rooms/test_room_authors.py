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

    avatar_path = f"{base}/user/{work.actor.user_id}/avatar"
    version = own["avatarRef"].removeprefix(f"{avatar_path}?v=")
    assert len(version) == 16 and all(ch in "0123456789abcdef" for ch in version)
    stale = ("0" if version[0] != "0" else "1") + version[1:]
    assert (await client.get(avatar_path, params={"v": stale})).status_code == 404
    assert (await client.get(avatar_path, params={"v": "A" * 16})).status_code == 422
    current = await client.get(avatar_path)
    assert current.status_code == 200 and current.content == avatar.content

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


@pytest.mark.parametrize("layer", ["organization", "company"])
async def test_photo_setting_withdraws_old_image_refs_and_preserves_each_persons_initials(
    client: AsyncClient,
    db: AsyncSession,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    layer: str,
) -> None:
    from datetime import UTC, datetime

    from app.feature_settings import ROOM_PROFILE_PHOTOS, with_feature
    from app.models.authz import ResourceGrant
    from app.models.organization import Organization, Tenant
    from tests.rooms.member_period_fixture import seed_confirmed_membership

    work = await make_direct_work(db)
    proof = ResourceGrant(
        org_id=work.room.org_id,
        tenant_id=work.room.tenant_id,
        resource_type="room",
        resource_id=work.room.id,
        relation="member",
        principal_type="user",
        principal_id=OTHER_USER_ID,
    )
    db.add(proof)
    await seed_confirmed_membership(db, OTHER_USER_ID, work.room)
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: work.authz)
    monkeypatch.setattr(settings, "user_avatar_dir", str(tmp_path))
    expected = {
        work.actor.user_id: ("민지", "민", "mint", "white"),
        OTHER_USER_ID: ("하늘", "하", "sky", "black"),
    }
    for uid, (name, _, color, shade) in expected.items():
        user = await db.get_one(User, uid)
        user.display_name, user.avatar_mode, user.avatar_color = name, "image", color
        path = tmp_path / str(uid) / "avatar.webp"
        path.parent.mkdir()
        Image.new("RGB", (160, 160), color=shade).save(path, "WEBP", lossless=True)
        user.avatar_image_path, user.avatar_updated_at = str(path), datetime.now(UTC)
    await db.commit()
    url = f"/api/rooms/{work.room.id}/authors"
    roster = await client.get(url)
    assert roster.status_code == 200, roster.text
    people = {
        UUID(entry["id"]): entry
        for entry in roster.json()["participants"]
        if entry["kind"] == "user"
    }
    assert set(people) == set(expected)
    for uid, (_, initials, color, shade) in expected.items():
        item = people[uid]
        assert (item["avatarInitials"], item["avatarColor"]) == (initials, color)
        path, version = item["avatarRef"].split("?v=")
        assert path == f"{url}/user/{uid}/avatar" and len(version) == 16
        photo = await client.get(item["avatarRef"])
        assert photo.status_code == 200
        with Image.open(BytesIO(photo.content)) as image:
            brightness = image.convert("L").getpixel((0, 0))
        assert brightness == (255 if shade == "white" else 0)

    org = await db.get_one(Organization, work.actor.org_id)
    org.settings = with_feature(org.settings, ROOM_PROFILE_PHOTOS, layer == "company")
    if layer == "company":
        tenant = await db.get_one(Tenant, work.actor.tenant_id)
        tenant.settings = with_feature(tenant.settings, ROOM_PROFILE_PHOTOS, False)
    await db.commit()

    response = await client.get(url)
    assert response.status_code == 200 and "avatarRef" not in response.text
    for entry in response.json()["participants"]:
        if entry["kind"] != "user":
            continue
        uid = UUID(entry["id"])
        assert (entry["avatarInitials"], entry["avatarColor"]) == expected[uid][1:3]
        assert (await client.get(people[uid]["avatarRef"])).status_code == 404


async def test_namecard_includes_only_the_current_viewers_safe_runner_description(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.authz.fake import FakeAuthz
    from app.authz.service import AuthzService
    from tests.authz.d04_support import allow

    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    work = await make_direct_work(db)
    agent = work.agents[0]
    agent.description = "자료를 찾아봅니다.\n공개된 출처를 표시합니다."
    await db.commit()
    allowed = await load_room_authors(db, work.actor, work.room, work.authz)
    own = allowed.get("agent", agent.id)
    assert own and own.description == "자료를 찾아봅니다. 공개된 출처를 표시합니다."
    assert "description" not in allowed.author("agent", agent.id).model_dump()
    restricted = AuthzService(
        FakeAuthz(allow(("can_view", f"room:{work.room.id}"))), mode="enforce"
    )
    directory = await load_room_authors(db, work.actor, work.room, restricted)
    same_agent = directory.get("agent", agent.id)
    assert same_agent and same_agent.description is None
    agent.description = "Only stored in /.moldy-offload/private"
    await db.commit()
    cleaned = await load_room_authors(db, work.actor, work.room, work.authz)
    own = cleaned.get("agent", agent.id)
    assert own and own.description is None


def _rgb(image: Image.Image, xy: tuple[int, int]) -> tuple[int, ...]:
    pixel = image.convert("RGB").getpixel(xy)
    assert isinstance(pixel, tuple)
    return pixel


async def test_agent_thumbnail_reads_the_stored_path_and_never_an_old_file_for_3d_rows(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "agent_image_dir", str(tmp_path))
    work = await make_direct_work(db)
    agent = work.agents[0]
    folder = tmp_path / str(agent.id)
    folder.mkdir()
    Image.new("RGB", (64, 64), (0, 0, 255)).save(folder / "avatar.png")
    render = folder / f"render-{uuid4()}.png"
    Image.new("RGB", (512, 512), (255, 0, 0)).save(render)
    agent.image_path, agent.image_source = str(render), "3d"
    await db.flush()

    body, mime = await read_room_avatar(db, work.actor, work.room, work.authz, "agent", agent.id)
    assert mime == "image/webp"
    with Image.open(BytesIO(body)) as preview:
        red, _green, blue = _rgb(preview, (40, 40))
        assert preview.size == (160, 160) and red > 200 and blue < 60

    render.unlink()
    with pytest.raises(NotFoundError):
        await read_room_avatar(db, work.actor, work.room, work.authz, "agent", agent.id)

    agent.image_source = None
    await db.flush()
    body, _ = await read_room_avatar(db, work.actor, work.room, work.authz, "agent", agent.id)
    with Image.open(BytesIO(body)) as preview:
        red, _green, blue = _rgb(preview, (30, 30))
        assert blue > 200 and red < 60

    agent.image_path = None
    await db.flush()
    authors = await load_room_authors(db, work.actor, work.room, work.authz)
    entry = authors.get("agent", agent.id)
    assert entry is not None and entry.avatar_ref is None
    with pytest.raises(NotFoundError):
        await read_room_avatar(db, work.actor, work.room, work.authz, "agent", agent.id)


@pytest.mark.asyncio
async def test_a_replayed_avatar_upload_keeps_one_image_in_the_room_thumbnail(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.exceptions import AppError
    from app.services.agent_avatar_upload import replace_agent_image
    from app.services.tenants.versioning import etag
    from tests.agent_avatar_support import png_bytes

    monkeypatch.setattr(settings, "agent_image_dir", str(tmp_path))
    work = await make_direct_work(db)
    agent = work.agents[0]
    agent.image_path, agent.image_source = None, None
    await db.flush()
    sent = png_bytes(color=(255, 0, 0))
    request = {
        "if_match": etag(agent.updated_at),
        "appearance_version": agent.office_appearance_version,
        "capture_version": 1,
        "replace_generated": False,
    }
    first = await replace_agent_image(db, agent.id, agent.tenant_id, sent, **request)
    with pytest.raises(AppError) as replay:
        await replace_agent_image(
            db, agent.id, agent.tenant_id, png_bytes(color=(0, 0, 255)), **request
        )
    assert replay.value.status == 409 and replay.value.code == "stale_version"

    renders = sorted((tmp_path / str(agent.id)).glob("render-*.png"))
    await db.refresh(agent)
    assert [Path(agent.image_path or "")] == renders and agent.image_source == "3d"
    assert first.image_etag == etag(agent.updated_at)
    body, _ = await read_room_avatar(db, work.actor, work.room, work.authz, "agent", agent.id)
    with Image.open(BytesIO(body)) as preview:
        red, _green, blue = _rgb(preview, (40, 40))
        assert red > 200 and blue < 60
