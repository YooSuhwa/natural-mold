from __future__ import annotations

import asyncio
import json
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agent_runtime import skill_executor_audit
from app.authz.org_context import OrgContext
from app.database import tenant_session
from app.dependencies import get_db
from app.llm_gateway import reserved
from app.models.system_llm_setting import SystemLlmSetting
from app.services import skill_evaluation_worker as runtime
from app.services import skill_evaluation_worker_leader as ownership
from app.services import skill_usage_service
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.skills.intake import agent_transport
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.conftest import TestSession
from tests.integration.agent_evaluation_providers import local_dependencies
from tests.skill_intake.test_agent_materials import BUNDLE, install
from tests.skill_intake.test_evaluation_routes import register


@dataclass
class AgentLane:
    client: httpx.AsyncClient
    path: str
    sessions: async_sessionmaker
    ctx: OrgContext
    skill_id: UUID
    events: Path

    async def submit(self) -> UUID:
        from tests.skill_intake.agent_admission import submit_agent

        run_id, _, _ = await submit_agent(
            self.client, self.path, options={"case_indexes": [0], "baseline_comparison": False}
        )
        return run_id

    async def assert_transactions_closed(self) -> None:
        waiting = text("""
            SELECT a.pid, a.state, l.locktype, l.mode
              FROM pg_stat_activity a
              LEFT JOIN pg_locks l ON l.pid = a.pid AND l.granted
               AND (l.database IS NULL OR l.database = a.datid)
             WHERE a.datname = current_database() AND a.usename = current_user
               AND a.pid <> pg_backend_pid()
               AND (a.xact_start IS NOT NULL OR l.locktype IN ('tuple', 'transactionid')
                    OR l.mode IN ('RowShareLock', 'RowExclusiveLock'))
        """)
        active = []
        try:
            async with asyncio.timeout(30), self.sessions() as db:
                while active := (await db.execute(waiting)).all():
                    await db.rollback()
        except TimeoutError:
            pytest.fail(f"Worker retained database transactions or locks during I/O: {active}")

    async def cancel(self, run_id: UUID) -> None:
        response = await self.client.post(
            f"{self.path}/runs/{run_id}/cancel", json={"reason": "user"}
        )
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "cancelled"

    def sent(self) -> list[dict]:
        if not self.events.exists():
            return []
        return [json.loads(line) for line in self.events.read_text().splitlines()]


@pytest.fixture
async def agent_lane(client, test_app, tmp_path, monkeypatch):
    with rls_lab() as lab, ExitStack() as stack:
        owner = create_async_engine(async_url(lab.admin_url))
        app = create_async_engine(async_url(lab.app_url))
        sessions = async_sessionmaker(app, expire_on_commit=False)
        router = SkillEvaluationWorker()
        try:
            monkeypatch.setitem(TestSession.kw, "bind", owner)
            async with TestSession() as db:
                await db.execute(
                    delete(SystemLlmSetting).filter_by(
                        role="text_primary", tenant_id=None, credential_id=None
                    )
                )
                ctx, skill, cases = await install(db, client, monkeypatch, tmp_path, BUNDLE)
                await register(db)
                path = f"/api/skills/{skill.id}/evaluations/{cases.id}"
                lane = AgentLane(client, path, sessions, ctx, skill.id, tmp_path / "model.jsonl")
            async with app.connect() as connection:
                assert await connection.scalar(
                    text(
                        "SELECT NOT rolsuper AND NOT rolbypassrls "
                        "FROM pg_roles WHERE rolname=current_user"
                    )
                )

            async def scoped_request():
                async with tenant_session(ctx, maker=sessions) as db:
                    yield db

            def unexpected_send(**kwargs):
                with lane.events.open("a") as stream:
                    print(json.dumps({"duplicate": True}), file=stream)
                pytest.fail("the replacement worker sent another model request")

            local_dependencies(stack)
            monkeypatch.setitem(test_app.dependency_overrides, get_db, scoped_request)
            monkeypatch.setattr("app.routers.skill_evaluations.skill_evaluation_worker", router)
            monkeypatch.setattr(runtime, "async_session", sessions)
            monkeypatch.setattr(
                reserved, "tenant_session", lambda ctx: tenant_session(ctx, maker=sessions)
            )
            monkeypatch.setattr(ownership, "engine", app)
            monkeypatch.setattr(ownership, "_leader_connection", None)
            monkeypatch.setattr(skill_usage_service, "async_session", sessions)
            monkeypatch.setattr(skill_executor_audit, "async_session", sessions)
            monkeypatch.setattr(agent_transport, "outbound_http_client", unexpected_send)
            yield lane
        finally:
            await router.stop()
            await app.dispose()
            await owner.dispose()
