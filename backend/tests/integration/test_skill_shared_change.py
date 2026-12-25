"""A shared skill's change and transfer under real foreign keys (PostgreSQL)."""

from pathlib import Path
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select

from app.authz import runtime
from app.authz.fake import FakeAuthz
from app.authz.service import AuthzService
from app.config import settings
from app.jobs.worker import Worker
from app.models.authz import ResourceGrant
from app.models.organization import Tenant
from app.models.skill import Skill
from app.models.skill_intake import SkillInstallation
from app.models.skill_revision import SkillRevision
from app.models.user import User
from app.services.user_service import delete_user
from app.skills.intake import scanner, workflow
from tests.authz.shared_skill_support import HELD, KEYS, package
from tests.authz.test_registration_policy_integration import signup_app
from tests.skill_intake.test_workflow import ROOT, safe


def ok(reply: Response) -> dict:
    assert reply.status_code < 300, reply.text
    return reply.json()


@pytest.mark.parametrize("leaves", ["skill", "account"])
async def test_a_waiting_change_outlives_a_transfer_or_its_author(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, leaves: str
) -> None:
    monkeypatch.setattr(settings, "registration_policy", "default_org")
    monkeypatch.setattr(settings, "allow_first_user_as_admin", True)
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(settings, "skill_inspector_image", "")
    monkeypatch.setattr(scanner, "scan", safe)
    async with signup_app(monkeypatch) as lab:
        monkeypatch.setattr("app.database.async_session", lab.sessions)
        client = lab.client
        allowed: set[tuple[str, str, str]] = set()

        async def enter(client: AsyncClient, path: str, email: str) -> UUID:
            client.cookies.clear()
            body = {"email": email, "password": "correct horse", "name": email.split("@")[0]}
            reply = ok(await client.post(f"/api/auth/{path}", json=body))
            client.headers["X-CSRF-Token"] = reply["csrf_token"]
            async with lab.sessions() as db:
                return await db.scalar(select(User.id).where(User.email == email)) or uuid4()

        async def inspect() -> None:
            worker = Worker(maker=lab.sessions, types=(workflow.JOB,), concurrency=1)
            assert await worker.run_once() == 1
            await worker.drain()

        async def choose(mode: str) -> None:
            async with lab.sessions() as db:
                skill = await db.get_one(Skill, skill_id)
                tenant = await db.get_one(Tenant, skill.tenant_id)
                tenant.settings = {**(tenant.settings or {}), "skill_intake": {"mode": mode}}
                await db.commit()

        def enforce() -> None:
            decided = AuthzService(FakeAuthz(frozenset(allowed)), mode="enforce")
            monkeypatch.setattr(runtime, "_current", decided)

        owner = await enter(client, "register", "owner@example.com")
        key = {"Idempotency-Key": "make"}
        files = {"file": ("memo.skill", package(KEYS), "application/zip")}
        row = ok(await client.post(ROOT, headers=key, files=files))
        await inspect()
        view = ok(await client.get(f"{ROOT}/{row['id']}"))
        proof = {name: view[name] for name in ("report_digest", "decision_digest")}
        made = ok(
            await client.post(
                f"{ROOT}/{row['id']}/commit", headers=key, json={**proof, "confirmed": True}
            )
        )
        skill_id = UUID(made["skill_id"])
        url = f"/api/skills/{skill_id}"

        editor = await enter(client, "register", "editor@example.com")
        async with lab.sessions() as db:
            skill = await db.get_one(Skill, skill_id)
            db.add(
                ResourceGrant(
                    org_id=skill.org_id,
                    tenant_id=skill.tenant_id,
                    resource_type="skill",
                    resource_id=skill_id,
                    relation="editor",
                    principal_type="user",
                    principal_id=editor,
                )
            )
            await db.commit()
        for user, role in ((owner, "owner"), (editor, "editor")):
            allowed |= {(f"user:{user}", held, f"skill:{skill_id}") for held in HELD[role]}
        enforce()
        ok(await client.put(f"{url}/files/notes.md", json={"content": "둘"}))
        await inspect()

        await enter(client, "login", "owner@example.com")
        final = owner
        if leaves == "account":
            async with lab.sessions() as db:
                await delete_user(db, editor)
                await db.commit()
        else:
            final = await enter(client, "register", "next@example.com")
            await enter(client, "login", "owner@example.com")
            ok(
                await client.post(
                    f"/api/resources/skill/{skill_id}/transfer", json={"new_owner_id": str(final)}
                )
            )
            allowed |= {(f"user:{final}", held, f"skill:{skill_id}") for held in HELD["owner"]}
            enforce()
            await enter(client, "login", "next@example.com")
            ok(await client.post(f"{url}/inspection/rescan", headers={"Idempotency-Key": "n"}))
            await inspect()
        state = ok(await client.get(f"{url}/inspection"))
        assert state["hold_state"] == "held"
        [change] = state["owner_check"]["changes"]
        assert change["changed_by"] == ("editor" if leaves == "skill" else None)
        await choose("off")
        assert (await client.get(f"{url}/files")).status_code == 409
        await choose("enforce")
        view = ok(await client.get(f"{ROOT}/{state['intake_id']}"))
        proof = {name: view[name] for name in ("report_digest", "decision_digest")}
        ok(
            await client.post(
                f"{url}/inspection/confirm",
                headers={"Idempotency-Key": "yes"},
                json={**proof, "confirmed": True},
            )
        )
        assert ok(await client.get(f"{url}/inspection"))["hold_state"] == "active"
        await choose("off")
        ok(await client.get(f"{url}/files"))
        async with lab.sessions() as db:
            current = (await db.get_one(Skill, skill_id)).current_revision_id
            assert await db.get(SkillRevision, current) is not None
            link = await db.scalar(select(SkillInstallation).filter_by(revision_id=current))
            assert link is not None and link.user_id == final
