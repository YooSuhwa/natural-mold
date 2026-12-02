"""The 3-0 route contract reviews every private input before room bindings are introduced."""

import asyncio
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.jwt import create_csrf_token
from app.config import settings
from app.main import create_app
from app.models.conversation import Conversation
from app.models.conversation_run_input import ConversationRunInput
from app.models.message_feedback import MessageFeedback
from app.models.share_link import ShareLink
from app.services.ag_ui_start_input import parse_start_input
from app.services.chat_resource_context_payload import extract_resource_context_request
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent
from tests.test_ag_ui_start import _wire
from tests.test_ag_ui_v1_read_recovery import _sign_in

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from rooms_contract.entry_http import (  # noqa: E402
    Entry,
    accepts_expectation,
    differences,
    discover,
    reviewed,
)


def test_registered_operations_match_room_entry_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "e2e_test_helpers_enabled", True)
    entries = reviewed()
    found = discover(create_app())
    assert differences(found, entries) == []
    assert [row for row in entries if not accepts_expectation(row)] == []
    # Each reviewed operation is required independently; the contract also rejects a
    # misplaced approval exception, including closing the legitimate decision surface.
    for row in entries:
        misplaced = "deny-room-id" if row.room.startswith("decider-") else "decider-bound-resume"
        assert not accepts_expectation(replace(row, room=misplaced))
        assert differences(found, [other for other in entries if other != row]) == [
            f"{row.operation}: unreviewed {sorted(row.inputs)}"
        ]


class RelatedBody(BaseModel):
    records: list[dict[str, "TargetBody"]]


class TargetBody(BaseModel):
    target: UUID = Field(alias="targetConversationId")


def test_new_path_query_opaque_body_and_nested_alias_require_review() -> None:
    app = FastAPI()

    @app.get("/preview/conversations/{id}", include_in_schema=False)
    def hidden_route(id: str, parent_thread_id: str) -> None:
        pass

    @app.post("/preview/review")
    def new_body_route(body: RelatedBody) -> None:
        pass

    @app.post("/preview/plain")
    def mapping_body(body: dict[str, Any]) -> str:
        return str(body["lookup"].get("threadId"))

    @app.get("/preview/projection")
    def projection() -> TargetBody:
        return TargetBody(targetConversationId=uuid4())

    @app.get("/preview/metadata")
    def no_conversation_id(message_id: UUID) -> None:
        pass

    found = discover(app)
    assert found == {
        ("GET", "/preview/conversations/{id}"): {"path.id", "query.parent_thread_id"},
        ("POST", "/preview/review"): {"body.records[].*.targetConversationId"},
        ("POST", "/preview/plain"): {"body.lookup.threadId"},
        ("GET", "/preview/projection"): {"related"},
    }
    # A previously reviewed private route that moves the ID from query to body is
    # a semantic change, even when the method and path are identical.
    old = Entry("POST", "/preview/plain", frozenset({"query.threadId"}), "deny-room-id")
    assert any(
        "query.threadId" in issue and "body.lookup.threadId" in issue
        for issue in differences(found, [old])
    )


def test_opaque_room_references_follow_actual_ag_ui_and_queue_parsers() -> None:
    owner, target = uuid4(), uuid4()
    wire = _wire(owner)
    wire.forwarded_props = {
        "moldy": {"resourceContext": {"resources": [{"kind": "conversation", "id": str(target)}]}}
    }
    parsed = parse_start_input(wire, owner)
    _, context = extract_resource_context_request(parsed.input_payload)
    assert context is not None
    assert [(item.kind, item.id) for item in context.resources] == [("conversation", target)]


async def test_private_http_projection_and_writes_require_an_eligible_conversation(
    raw_client: AsyncClient, raw_test_app: FastAPI, db: AsyncSession
) -> None:
    # Keep the owner, organization and agent fixed. Changing only the source
    # distinguishes a Room denial from an absent conversation or foreign owner.
    cid = await seed_conversation_with_agent()
    client = raw_client
    _sign_in(client)
    csrf = create_csrf_token(TEST_USER_ID)
    client.cookies.set(settings.cookie_name_csrf, csrf)
    client.headers["X-CSRF-Token"] = csrf
    base = f"/api/conversations/{cid}"
    assert (await client.get(base + "/artifacts")).status_code == 200
    conv = await db.get(Conversation, cid)
    assert conv is not None
    conv.source = "room"
    await db.commit()

    failures = []
    registered = raw_test_app.openapi()["paths"]
    # The events route requires exactly one of runId or physicalRunId. Its two
    # alternative fields are individually optional in the standard OpenAPI schema.
    query_values = {
        "runId": "entry-contract-run",
        "afterCheckpointId": "entry-contract-head",
        "message_id": str(uuid4()),
    }
    for entry in reviewed():
        if (
            entry.method != "GET"
            or entry.room != "deny-room-id"
            or entry.path.startswith("/api/e2e/")
        ):
            continue
        if entry.inputs != {"path.conversation_id"} or entry.path.count("{") != 1:
            continue
        params = registered[entry.path]["get"].get("parameters", [])
        query = {
            p["name"]: query_values[p["name"]]
            for p in params
            if p["in"] == "query" and p.get("required")
        }
        if entry.path.endswith("/ag-ui/events"):
            query["runId"] = query_values["runId"]
        path = entry.path.format(conversation_id=cid)
        async with asyncio.timeout(5):
            response = await client.get(path, params=query)
        if response.status_code != 404:
            failures.append((entry.method, path, response.status_code))
    assert failures == []

    wire = _wire(cid)
    requests = [
        ("GET", base + "/messages?view=export", None),
        ("POST", base + "/share", None),
        ("POST", base + "/ag-ui/runs", wire.model_dump(mode="json", by_alias=True)),
        ("POST", "/api/messages/example/feedback", {"rating": "up", "conversation_id": str(cid)}),
    ]
    for method, path, body in requests:
        response = await client.request(method, path, json=body)
        assert response.status_code == 404, (path, response.status_code)
    for model in (ShareLink, MessageFeedback, ConversationRunInput):
        assert await db.scalar(select(func.count()).select_from(model)) == 0
