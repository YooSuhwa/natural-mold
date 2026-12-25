"""A skill its owner shared with another member, driven through the routes as either of them."""

import io
import zipfile
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import runtime
from app.authz.fake import FakeAuthz
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.authz.service_types import AuthzMode
from app.dependencies import CurrentUser, get_current_user
from app.models.authz import ResourceGrant
from app.models.organization import Tenant
from app.models.skill import Skill
from app.skills.intake import scanner
from tests.authz.d04_support import OTHER_USER_ID as EDITOR
from tests.authz.d04_support import seed_scope
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID as OWNER
from tests.conftest import TestSession
from tests.skill_intake.test_workflow import ROOT, run_job, safe, setup

HELD = {
    "viewer": ("can_use", "can_view"),
    "editor": ("can_use", "can_view", "can_edit"),
    "manager": ("can_use", "can_view", "can_edit", "can_share", "can_revoke", "can_delete"),
    "owner": ("can_use", "can_view", "can_edit", "can_share", "can_revoke", "can_delete")
    + ("can_govern",),
}


def body(text: str) -> str:
    return f"---\nname: memo\ndescription: 메모\n---\n{text}"


KEYS = """credential_requirements:
  - key: api
    definition_key: http_bearer
    required: true
    label: API
    fields: [token]
    env_map: {token: API_TOKEN}
"""


def package(declaration: str | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("SKILL.md", body("하나"))
        archive.writestr("notes.md", "하나")
        if declaration:
            archive.writestr("agents/moldy.yaml", declaration)
    return buffer.getvalue()


@dataclass
class Shared:
    client: AsyncClient
    app: FastAPI
    patch: pytest.MonkeyPatch
    inspected: bool
    allowed: set[tuple[str, str, str]]
    mode: AuthzMode = "enforce"

    def act_as(self, user_id: UUID) -> None:
        user = CurrentUser(id=user_id, email="member@test.com", name="M", is_super_user=False)
        self.app.dependency_overrides[get_current_user] = lambda: user
        authz = AuthzService(FakeAuthz(frozenset(self.allowed)), mode=self.mode)
        self.app.dependency_overrides[get_authz] = lambda: authz
        self.patch.setattr(runtime, "_current", authz)

    def allow(self, user_id: UUID, role: str, skill_id: str) -> None:
        self.allowed |= {(f"user:{user_id}", held, f"skill:{skill_id}") for held in HELD[role]}

    async def share(self, skill_id: str, role: str) -> None:
        """The owner's skill, shared with the editor as ``role``; the editor is signed in."""
        async with TestSession() as db:
            db.add(
                ResourceGrant(
                    org_id=TEST_ORG_ID,
                    tenant_id=TEST_TENANT_ID,
                    resource_type="skill",
                    resource_id=UUID(skill_id),
                    relation=role,
                    principal_type="user",
                    principal_id=EDITOR,
                )
            )
            await db.commit()
        self.allow(OWNER, "owner", skill_id)
        self.allow(EDITOR, role, skill_id)
        self.act_as(EDITOR)

    async def create(self, kind: str, role: str) -> str:
        """A new skill that is shared at once. A ``keyed`` one is a package that asks for a key."""
        create = (f"user:{OWNER}", "cap_create_skill", f"organization:{TEST_ORG_ID}")
        self.allowed.add(create)
        self.act_as(OWNER)
        key = {"Idempotency-Key": uuid4().hex}
        text = {"name": "memo", "description": "메모", "content": body("하나")}
        data = package(KEYS if kind == "keyed" else None)
        files = {"file": ("memo.skill", data, "application/zip")}
        if self.inspected:
            row = await (
                self.client.post(f"{ROOT}/text", headers=key, json=text)
                if kind == "text"
                else self.client.post(ROOT, headers=key, files=files)
            )
            assert row.status_code == 202, row.text
            await run_job()
            view = (await self.client.get(f"{ROOT}/{row.json()['id']}")).json()
            proof = {name: view[name] for name in ("report_digest", "decision_digest")}
            made = await self.client.post(
                f"{ROOT}/{view['id']}/commit", headers=key, json={**proof, "confirmed": True}
            )
            skill_id = made.json()["skill_id"]
        elif kind == "text":
            made = await self.client.post("/api/skills", json=text)
            skill_id = made.json()["id"]
        else:
            made = await self.client.post("/api/skills/upload", files=files)
            skill_id = made.json()["id"]
        assert made.status_code == 201, made.text
        await self.share(skill_id, role)
        return skill_id


@pytest.fixture(params=[False, True], ids=["unchecked", "inspected"])
async def shared(
    request: pytest.FixtureRequest,
    client: AsyncClient,
    db: AsyncSession,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> AsyncIterator[Shared]:
    await seed_scope(db)
    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(scanner, "scan", safe)
    if not request.param:
        tenant = await db.get_one(Tenant, TEST_TENANT_ID)
        tenant.settings = {**tenant.settings, "skill_intake": {"mode": "off"}}
        await db.commit()
    signed_in = test_app.dependency_overrides.get(get_current_user)
    yield Shared(client, test_app, monkeypatch, request.param, set())
    test_app.dependency_overrides.pop(get_authz, None)
    test_app.dependency_overrides[get_current_user] = signed_in  # type: ignore[assignment]


async def stored(skill_id: str) -> Skill:
    async with TestSession() as db:
        return await db.get_one(Skill, UUID(skill_id))


async def version(skill_id: str) -> dict[str, str]:
    """Only the tool requirements ask for the version they were opened at."""
    return {"If-Match": f'"{(await stored(skill_id)).current_revision_id}"'}


SAVES: dict[str, tuple[str, str, str, dict]] = {
    "name": ("text", "PATCH", "", {"json": {"name": "새 이름", "description": "새 설명"}}),
    "body": ("text", "PUT", "/content", {"json": {"content": body("둘")}}),
    "tools": ("text", "PUT", "/tool-requirements", {"json": {"requirements": []}}),
    "file": ("package", "PUT", "/files/notes.md", {"json": {"content": "둘"}}),
    "add": (
        "package",
        "POST",
        "/files",
        {"data": {"rel_path": "more.md"}, "files": {"file": ("more.md", b"x", "text/plain")}},
    ),
    "remove": ("package", "DELETE", "/files/notes.md", {}),
}


async def save(shared: Shared, skill_id: str, name: str, headers: dict[str, str]) -> Response:
    _, method, path, sent = SAVES[name]
    return await shared.client.request(
        method, f"/api/skills/{skill_id}{path}", headers=headers, **sent
    )
