"""The paths that a paid evaluation can take, and a stand-in for agentgateway's part of a send."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Coroutine
from types import ModuleType
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.agent_runtime import lease_owned_model_client
from app.config import settings
from app.llm_authz import server
from app.llm_authz.contract import (
    GATEWAY,
    KEY,
    MODEL,
    PATH,
    REASON,
    TOKEN_HEADERS,
    UPSTREAM,
    VERDICT,
)
from app.models.execution_contract import Attempt, Participant
from app.models.skill_evaluation import SkillEvaluationRun
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.skills.intake import evaluation_send
from app.skills.intake.evaluation_send import CALLER
from tests.sqlite_test_engine import TestSession

GATEWAY_URL = "http://gateway.example.test"

type ModelServer = Callable[[httpx.Request], Awaitable[httpx.Response]]


def quote_on(monkeypatch: pytest.MonkeyPatch, path: str | None) -> None:
    """Sign new quotes for ``path``. Versions before LLM Gateway wrote "legacy" or nothing."""
    monkeypatch.setattr(evaluation_send, "NEW_PATH", path)


@pytest.fixture(params=["legacy", "llm_gateway"])
def send_path(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """The first run was accepted before the upgrade or after it. Its worker is a new one."""
    quote_on(monkeypatch, request.param)
    run_once = SkillEvaluationWorker.run_once

    async def upgraded(self: SkillEvaluationWorker, *args: Any, **kwargs: Any) -> Any:
        quote_on(monkeypatch, "llm_gateway")
        return await run_once(self, *args, **kwargs)

    monkeypatch.setattr(SkillEvaluationWorker, "run_once", upgraded)
    return request.param


def send_through(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[ModuleType], Callable[[Any], Awaitable[Any]]],
) -> None:
    """Answer the model SDKs in place of the network. ``handler`` gets their HTTP library."""
    monkeypatch.setattr(
        lease_owned_model_client,
        "_new_async_transport",
        lambda lib: lib.MockTransport(handler(lib)),
    )


async def paths_taken(db: Any) -> set[str]:
    """Each attempt must have left on the path that its own quote names."""
    rows = await db.execute(
        select(Attempt.purpose, SkillEvaluationRun.run_config["quote"]["send_path"].as_string())
        .join(Participant, Participant.participant_id == Attempt.participant_id)
        .join(SkillEvaluationRun, SkillEvaluationRun.id == Participant.job_id)
    )
    taken = set()
    for purpose, path in rows:
        assert purpose == (CALLER if path == "llm_gateway" else None)
        taken.add(path)
    return taken


class LocalGateway:
    """Ask the real authorization server for the key, then call a stand-in for the model."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, model: ModelServer, maker: Any = TestSession
    ) -> None:
        monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
        monkeypatch.setattr(settings, "llm_agentgateway_url", GATEWAY_URL)
        monkeypatch.setattr(settings, "llm_authz_token_secret", "t" * 32)
        monkeypatch.setattr(settings, "llm_authz_gateway_secret", "g" * 32)
        self.model = model
        self.authz = httpx.ASGITransport(app=server.create_app(maker=maker))
        self.verdicts: list[str] = []

    def handler(self, lib: ModuleType = httpx) -> Callable[[Any], Coroutine[Any, Any, Any]]:
        async def send(request: Any) -> Any:
            assert str(request.url).startswith(GATEWAY_URL + "/")
            answer = await self._send(request)
            return lib.Response(
                answer.status_code, headers=answer.headers.raw, content=answer.content
            )

        return send

    async def _send(self, request: Any) -> httpx.Response:
        prefix, _, path = request.url.path.removeprefix("/").partition("/")
        name, scheme = TOKEN_HEADERS[prefix]
        asked = {
            GATEWAY: settings.llm_authz_gateway_secret,
            PATH: request.url.path,
            MODEL: json.loads(request.content)["model"],
            name: request.headers[name],
        }
        async with httpx.AsyncClient(transport=self.authz, base_url="http://authz.test") as client:
            verdict = await client.post(f"/authorize/{prefix}", headers=asked)
        self.verdicts.append(verdict.headers.get(REASON, verdict.headers[VERDICT]))
        if verdict.is_error:
            return verdict
        hidden = {name, "host", "content-length"}
        headers = {key: value for key, value in request.headers.items() if key not in hidden}
        headers[name] = scheme + verdict.headers[KEY]
        host = {"openai": "https://api.openai.com/", "anthropic": "https://api.anthropic.com/"}
        sent = httpx.Request("POST", host[prefix] + path, headers=headers, content=request.content)
        try:
            answer = await self.model(sent)
        except httpx.ConnectError:
            return httpx.Response(503)
        answer.headers[UPSTREAM] = "1"
        return answer
