"""Count SQL and real OpenFGA HTTP calls during marked Rooms listing requests."""

import json
import os
from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import anyio
from app.main import app as product
from openfga_sdk.rest import RESTClientObject
from sqlalchemy import event
from sqlalchemy.engine import Engine
from starlette.datastructures import QueryParams
from starlette.types import Message, Receive, Scope, Send


@dataclass
class Sample:
    statements: Counter[str] = field(default_factory=Counter)
    operations: Counter[str] = field(default_factory=Counter)
    room_batches: list[int] = field(default_factory=list)
    checked_rooms: set[str] = field(default_factory=set)
    room_single_checks: int = 0


active: ContextVar[Sample | None] = ContextVar("room_list_sample", default=None)
metrics_file = Path(os.environ["ROOMS_LIST_METRICS_FILE"])


@event.listens_for(Engine, "before_cursor_execute")
def observe_sql(
    connection: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool
) -> None:
    if (sample := active.get()) is not None:
        # Keep repeated statement shapes in memory. SQL text and bound values never enter the file.
        template = context.compiled.string if context.compiled is not None else statement
        sample.statements[template] += 1


original_request = RESTClientObject.request


@wraps(original_request)
async def observe_openfga(
    self: RESTClientObject, method: str, url: str, *args: Any, **kwargs: Any
) -> Any:
    if (sample := active.get()) is not None:
        operation = urlsplit(url).path.rsplit("/", 1)[-1]
        label = operation if operation in {"batch-check", "check", "list-objects"} else "other"
        sample.operations[label] += 1
        body = kwargs.get("body") or {}
        if operation == "batch-check":
            objects = [
                item["tuple_key"]["object"]
                for item in body["checks"]
                if item["tuple_key"]["relation"] == "can_view"
                and item["tuple_key"]["object"].startswith("room:")
            ]
            if objects:
                sample.room_batches.append(len(objects))
                sample.checked_rooms.update(objects)
        elif operation == "check" and body["tuple_key"]["object"].startswith("room:"):
            sample.room_single_checks += 1
    return await original_request(self, method, url, *args, **kwargs)


RESTClientObject.request = observe_openfga


async def app(scope: Scope, receive: Receive, send: Send) -> None:
    if (
        scope["type"] != "http"
        or scope["method"] != "GET"
        or scope["path"] != "/api/rooms"
        or (b"x-moldy-room-list-budget", b"measure") not in scope["headers"]
    ):
        await product(scope, receive, send)
        return
    query = QueryParams(scope["query_string"])
    page_size = query.get("limit")
    if page_size not in {"1", "50"}:
        await product(scope, receive, send)
        return
    sample = Sample()
    status = 0
    response_body = bytearray()

    async def measured_send(message: Message) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
        if message["type"] == "http.response.body":
            response_body.extend(message.get("body", b""))
        if message["type"] == "http.response.body" and not message.get("more_body"):
            returned = (
                {"room:" + row["id"] for row in json.loads(response_body)["items"]}
                if status == 200
                else set()
            )
            receipt = {
                "limit": int(page_size),
                "filtered": "search" in query,
                "status": status,
                "sql_statements": sample.statements.total(),
                "max_repeated_sql_shape": max(sample.statements.values(), default=0),
                "openfga_requests": sample.operations,
                "room_view_batch_sizes": sample.room_batches,
                "distinct_rooms_checked_in_batches": len(sample.checked_rooms),
                "returned_rooms_checked_in_batches": len(returned & sample.checked_rooms),
                "room_single_checks": sample.room_single_checks,
            }
            async with await anyio.open_file(metrics_file, "a", encoding="utf-8") as output:
                await output.write(json.dumps(receipt) + "\n")
        await send(message)

    token = active.set(sample)
    try:
        await product(scope, receive, measured_send)
    finally:
        active.reset(token)
