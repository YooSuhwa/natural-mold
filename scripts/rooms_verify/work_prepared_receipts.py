"""Verify a materialized Room task and an attempted repeat on the real worker."""

# ruff: noqa: S101 -- assertions are the acceptance criteria.

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from aiohttp import web
from aiohttp.test_utils import TestServer
from room_http import checked
from sqlalchemy import select
from work_fixtures import build_fixture
from work_runtime import wait_run
from work_runtime_observer import observations_for

from app.authz.company_catalog import MODEL_ORGS_KEY, with_designation
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.models.model import Model
from app.models.organization import Tenant

if TYPE_CHECKING:
    from work_fixtures import WorkFixture
    from work_processes import WorkProcesses


CHILD_INPUT = "Check the local prepared room fixture."
CALL_ID = "room_fixture_delegate"


class PreparedProvider:
    """An OpenAI-compatible loopback endpoint. All authorization and dispatch run in Moldy."""

    def __init__(self) -> None:
        self.key = uuid4().hex
        self.repeat = False
        self.sends: list[str] = []

    async def respond(self, request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != f"Bearer {self.key}":
            raise web.HTTPUnauthorized
        body = await request.json()
        child = any(m.get("content") == CHILD_INPUT for m in body["messages"])
        self.sends.append("child" if child else "root")
        delegate = not child and (len(self.sends) == 1 or self.repeat)
        if len(self.sends) > 3:
            raise web.HTTPConflict(text="The same delegation was dispatched twice")
        message: dict[str, Any] = {"role": "assistant", "content": "Done."}
        if delegate:
            if "task" not in {t["function"]["name"] for t in body["tools"]}:
                raise web.HTTPBadRequest(text="The model was not offered a task tool")
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": CALL_ID,
                        "type": "function",
                        "function": {
                            "name": "task",
                            "arguments": json.dumps(
                                {
                                    "description": CHILD_INPUT,
                                    "subagent_type": "general-purpose",
                                }
                            ),
                        },
                    }
                ],
            }
        finish = "tool_calls" if delegate else "stop"
        base = {"id": f"chatcmpl-{uuid4().hex}", "created": 1, "model": body["model"]}
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if not body.get("stream"):
            return web.json_response(
                {
                    **base,
                    "object": "chat.completion",
                    "usage": usage,
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                }
            )
        if delegate:
            message["tool_calls"][0]["index"] = 0
        rows = [
            {"choices": [{"index": 0, "delta": message, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
            {"choices": [], "usage": usage},
        ]
        frames = [json.dumps({**base, "object": "chat.completion.chunk", **row}) for row in rows]
        return web.Response(
            content_type="text/event-stream",
            text="".join(f"data: {frame}\n\n" for frame in [*frames, "[DONE]"]),
        )


async def _configure(fixture: WorkFixture, url: str, key: str) -> None:
    async with fixture.client("manager") as manager:
        credential = await checked(
            manager,
            "POST",
            "/api/credentials",
            201,
            json={
                "definition_key": "openai_compatible",
                "name": "Prepared Room fixture provider",
                "data": {"api_key": key, "base_url": url},
            },
        )
        async with fixture.db("manager") as db:
            model = Model(
                tenant_id=fixture.tenant_id,
                provider="openai_compatible",
                model_name="room-prepared-fixture",
                display_name="Prepared Room fixture",
                base_url=url,
                default_credential_id=UUID(credential.json()["id"]),
                cost_per_input_token=0,
                cost_per_output_token=0,
            )
            db.add(model)
            await db.flush()
            model_id = model.id
            tenant = await db.get_one(Tenant, fixture.tenant_id)
            tenant.settings = with_designation(
                tenant.settings, MODEL_ORGS_KEY, model_id, [fixture.org_id]
            )
        await checked(
            manager, "PUT", f"/api/agents/{fixture.agent_a}", 200, json={"model_id": str(model_id)}
        )


async def _case(
    fixture: WorkFixture, provider: PreparedProvider, directory: Path
) -> dict[str, Any]:
    provider.sends.clear()
    message = await fixture.approved(agent_ids=[fixture.agent_a])
    request = await fixture.admit(message, [fixture.agent_a])
    run_id, _, status = await wait_run(fixture, request.id)
    async with fixture.db() as db:
        run = await db.get_one(ConversationRun, run_id)
        assert run.runtime_materialization_sha256
        assert run.runtime_materialized_at
        assert run.worker_instance_id
        assert run.owner_generation == 1
        if provider.repeat:
            assert run.error_message == "child_launch_duplicate"
        (receipt,) = (
            await db.scalars(
                select(ConversationRunToolReceipt).where(
                    ConversationRunToolReceipt.run_id == run_id
                )
            )
        ).all()
        assert (
            receipt.tool_call_id,
            receipt.tool_name,
            receipt.effect_kind,
            receipt.status,
            receipt.owner_generation,
        ) == (CALL_ID, "task", "external_write", "completed", 1)
    assert any(row["run_id"] == str(run_id) for row in observations_for(directory, "job_start"))
    assert provider.sends == ["root", "child", "root"]
    assert status == ("failed" if provider.repeat else "completed")
    return {
        "status": status,
        "provider_sends": list(provider.sends),
        "completed_task_receipts": 1,
        "duplicate_child_rejected": provider.repeat,
        "generation": 1,
    }


async def verify(fixture: WorkFixture, workers: WorkProcesses) -> dict[str, Any]:
    # The turnover case withdraws grants. Give this check its own ordinary identities and grants.
    fx = await build_fixture(fixture.api_base, "prepared")
    provider = PreparedProvider()
    app = web.Application()
    app.router.add_post("/v1/chat/completions", provider.respond)
    async with TestServer(app, host="127.0.0.1") as server:
        await _configure(fx, str(server.make_url("/v1")), provider.key)
        await workers.stop()
        workers.env["PREPARED_RUN_LEASE_ENABLED"] = "true"
        await workers.restart_api()
        await workers.start()
        directory = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
        marker = directory / "record-job-starts"
        marker.touch(exist_ok=False)
        try:
            normal = await _case(fx, provider, directory)
            provider.repeat = True
            repeated = await _case(fx, provider, directory)
        finally:
            marker.unlink(missing_ok=True)
        return {
            "provider": "loopback OpenAI-compatible HTTP",
            "ordinary": normal,
            "repeated_task": repeated,
        }
