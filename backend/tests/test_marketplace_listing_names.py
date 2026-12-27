from typing import get_args
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.config import settings
from app.marketplace.schemas import MarketplaceItemOut
from app.models.agent import Agent
from app.models.marketplace import MarketplaceItem, MarketplacePublicationLink
from app.models.model import Model
from app.models.skill import Skill
from app.skills.intake import scanner
from tests.authz.d05_support import BASE
from tests.authz.reviewed_install import reviewed_root
from tests.authz.unit_scope_fixture import ensure_unit_scope
from tests.skill_intake.test_workflow import ROOT, run_job, safe
from tests.test_marketplace_listing import _client_for_user, _user
from tests.test_marketplace_mcp_server import _server
from tests.test_marketplace_publish import _skill_md

KINDS = get_args(MarketplaceItemOut.model_fields["resource_type"].annotation)
NAMES = [
    ("면접 도우미", "회계 상담 봇"),
    ("AI 면접 도우미", "AI 회계 상담"),
    ("여행 도우미 2", "요약 도우미 2"),
    ("C++ Helper", "C# Helper"),
    ("Sample", "Sample"),
    ("Sample Alpha", "Sample Beta"),
    ("İ" * 120, "İ" * 119 + "I"),
]
ITEMS = f"{BASE}/items"


@pytest.fixture
async def members(db, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    owner, viewer = _user(uuid4()), _user(uuid4())
    await ensure_unit_scope(db, owner)
    await ensure_unit_scope(db, viewer)
    await db.commit()
    return owner, viewer


async def reviewed_skill(client, origin, data, key):
    headers = {"Idempotency-Key": key}
    response = await client.post(f"{ROOT}/{origin}", headers=headers, json=data)
    assert response.status_code == 202, response.text
    url = ROOT + "/" + response.json()["id"]
    await run_job()
    view = (await client.get(url)).json()
    assert view["state"] == "ready"
    proof = {key: view[key] for key in ("report_digest", "decision_digest")}
    result = await client.post(url + "/commit", headers=headers, json=proof)
    assert result.status_code == 201, result.text
    return result.json()


async def make_skill(db, owner, label):
    async with await _client_for_user(owner) as intake:
        data = {"name": label, "description": "demo", "content": _skill_md(label)}
        result = await reviewed_skill(intake, "text", data, label)
        return await db.get_one(Skill, UUID(result["skill_id"]))


@pytest.fixture
async def sources(kind, members, db, monkeypatch):
    owner, _ = members
    ctx = await ensure_unit_scope(db, owner)
    if kind == "skill":
        monkeypatch.setattr(scanner, "scan", safe)
        await db.commit()
        return [await make_skill(db, owner, label) for label in ("sample-a", "sample-b")]
    if kind == "agent":
        model = Model(
            id=uuid4(),
            provider="openai",
            model_name="gpt-5-mini",
            display_name="Sample",
            is_visible=True,
            is_default=True,
        )
        db.add(model)
        await db.flush()
        rows = [
            Agent(
                id=uuid4(),
                user_id=owner.id,
                name=f"Sample {i}",
                description=f"Demo {i}",
                system_prompt="Sample",
                runtime_name=f"agent_{uuid4().hex[:16]}",
                model_id=model.id,
                status="active",
                org_id=ctx.org_id,
                tenant_id=ctx.tenant_id,
            )
            for i in range(2)
        ]
    elif kind == "mcp":
        rows = [
            _server(
                user_id=owner.id,
                name=f"Sample {i}",
                credential_id=None,
                headers={},
                url=f"https://sample{i}.example.test/mcp",
            )
            for i in range(2)
        ]
    else:
        pytest.fail(f"Add a publishing fixture for {kind}")
    db.add_all(rows)
    await db.commit()
    return rows


async def publish(client, kind, source, name, visibility="public", **fields):
    response = await client.post(
        f"{ITEMS}/from-{kind}/{source.id}",
        json={"name": name, "description": source.name, "visibility": visibility, **fields},
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("names", NAMES, ids=[f"pair-{n}" for n in range(len(NAMES))])
async def test_listing_names(kind, names, members, sources, db):
    owner, _ = members
    async with await _client_for_user(owner) as client:
        first, second = [
            await publish(client, kind, row, name) for row, name in zip(sources, names, strict=True)
        ]
        assert first["id"] != second["id"]
        assert first["slug"] != second["slug"]
        for item, source in zip((first, second), sources, strict=True):
            assert len(item["slug"]) <= 220
            link = await db.scalar(
                select(MarketplacePublicationLink).filter_by(item_id=UUID(item["id"]))
            )
            assert link is not None
            assert source.id in (
                link.source_agent_id,
                link.source_mcp_server_id,
                link.source_skill_id,
            )
            again = await publish(client, kind, source, item["name"])
            assert again["id"] == item["id"]
            assert again["slug"] == item["slug"]
            assert again["latest_version"]["id"] == item["latest_version"]["id"]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("explicit", [False, True])
async def test_listing_revisions(kind, members, sources, db, explicit):
    owner, _ = members
    source = sources[0]
    async with await _client_for_user(owner) as client:
        first = await publish(client, kind, source, "Alpha")
        renamed = await publish(client, kind, source, "Alpha!")
        assert renamed["id"] != first["id"]
        if kind == "skill":
            changed = await client.put(
                f"/api/skills/{source.id}/content",
                json={"content": _skill_md(source.name) + "Revised"},
            )
            assert changed.status_code == 200, changed.text
            await run_job()
        elif kind == "agent":
            source.description = "Revised"
        else:
            source.url = "https://updated.example.test/mcp"
        await db.commit()
        if explicit:
            response = await client.post(
                f"{ITEMS}/{first['id']}/versions/from-{kind}/{source.id}", json={}
            )
            assert response.status_code == 200, response.text
            updated = response.json()
        else:
            updated = await publish(client, kind, source, "Alpha")
        assert updated["id"] == first["id"]
        assert updated["slug"] == first["slug"]
        assert updated["latest_version"]["id"] != first["latest_version"]["id"]
        assert updated["latest_version"]["version_number"] == 2
        same = await publish(client, kind, source, "Alpha")
        assert same["latest_version"]["id"] == updated["latest_version"]["id"]


@pytest.mark.parametrize("kind", KINDS)
async def test_listing_recipients(kind, members, sources):
    owner, viewer = members
    async with await _client_for_user(owner) as client:
        first = await publish(
            client, kind, sources[0], "Alpha", "restricted", acl_user_ids=[str(viewer.id)]
        )
        await publish(client, kind, sources[1], "Alpha!")
        response = await client.get(f"{ITEMS}/{first['id']}/acl")
        assert response.status_code == 200
        assert [row["user_id"] for row in response.json()["items"]] == [str(viewer.id)]


@pytest.mark.parametrize("kind", KINDS)
async def test_listing_installation(kind, members, sources, db):
    owner, viewer = members
    async with await _client_for_user(owner) as client, await _client_for_user(viewer) as reader:
        first = await publish(client, kind, sources[0], "Alpha")
        row = await db.get_one(MarketplaceItem, UUID(first["id"]))
        row.is_listed = True
        row.tenant_publication = "approved"
        await db.commit()
        url = f"{ITEMS}/{first['id']}"
        review = await reviewed_root(reader, first["id"], {}) if kind in {"agent", "skill"} else {}
        if kind == "skill":
            data = {
                "item_id": first["id"],
                "version_id": first["latest_version"]["id"],
                "review": review,
            }
            await reviewed_skill(reader, "marketplace", data, "install")
        else:
            response = await reader.post(
                url + "/install", json={"install_mode": "new_copy", **review}
            )
            assert response.status_code == 201, response.text
        second = await publish(client, kind, sources[1], "Alpha!", "private")
        response = await reader.get(url)
        assert response.status_code == 200
        detail = response.json()
        for key in ("name", "description", "visibility", "latest_version"):
            assert detail[key] == first[key]
        assert detail["installation"]["installed"]
        assert detail["installation"]["update_available"] is False
        other = await db.get_one(MarketplaceItem, UUID(second["id"]))
        assert not other.is_listed
        assert other.tenant_publication == "none"


@pytest.mark.parametrize("kind", KINDS)
async def test_listing_identity(kind, members, sources, db):
    owner, _ = members
    async with await _client_for_user(owner) as client:
        first = await publish(client, kind, sources[0], "Sample")
        item = await db.get_one(MarketplaceItem, UUID(first["id"]))
        item.slug = "custom"
        item.tenant_publication = "approved"
        item.is_listed = True
        await db.commit()
        again = await publish(client, kind, sources[0], "Sample")
        assert again["slug"] == "custom"
        assert again["id"] == first["id"]
        link = await db.scalar(select(MarketplacePublicationLink).filter_by(item_id=item.id))
        assert link is not None
        await db.delete(link)
        await db.commit()
        separate = await publish(client, kind, sources[0], "Sample")
        assert separate["id"] != first["id"]
        row = await db.get_one(MarketplaceItem, UUID(separate["id"]))
        assert row.tenant_publication == "none"
        assert not row.is_listed
        await db.refresh(item)
        assert item.tenant_publication == "approved"
        assert item.is_listed


@pytest.mark.parametrize("kind", ["mcp"])
async def test_listing_ownership(kind, members, sources, db):
    owner, viewer = members
    async with await _client_for_user(owner) as client, await _client_for_user(viewer) as other:
        first = await publish(client, kind, sources[0], "Alpha")
        sources[0].user_id = viewer.id
        await db.commit()
        moved = await publish(other, kind, sources[0], "Alpha")
        assert moved["id"] != first["id"]
        url = f"{ITEMS}/from-{kind}/{sources[0].id}"
        body = {"name": "Alpha", "visibility": "public"}
        assert (await client.post(url, json=body)).status_code == 404
        await db.delete(sources[0])
        await db.commit()
        assert (await other.post(url, json=body)).status_code == 404
        replacement = await publish(client, kind, sources[1], "Alpha")
        assert replacement["id"] != first["id"]
