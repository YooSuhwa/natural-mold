"""Extract the Rooms entry contract from registered FastAPI operations, including hidden routes.

Run this through backend/tests/rooms/test_entry_inventory.py. Only inputs and selected
private projections are examined. A response-only ID never becomes a caller-supplied ID.
The TSV records the private execution and room-reader behavior of each registered entry.
"""

from __future__ import annotations

import ast
import csv
import inspect
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from copy import copy
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from textwrap import dedent
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from fastapi.routing import APIRoute

Schema = dict[str, Any]
Operation = tuple[str, str]
SNAPSHOT = Path(__file__).with_name("entry_http.tsv")
ID_NAME = re.compile(r"(?:conversation|thread|conv|chat)ids?$", re.IGNORECASE)

# Some private routes accept a related row, a share token, or no identifier at all.
# Their result shape can be an untyped stream, a file, a count, or an empty response.
# Include every method on these resource families even without typed IDs in the response.
RELATED = re.compile(
    r"^/api/(?:artifacts|shares|jobs|approvals|notifications)(?:/|$)"
    r"|^/api/uploads/\{upload_id\}"
    r"|^/api/messages/\{message_id\}/feedback$"
    r"|^/api/(?:agents/\{agent_id\}/)?triggers(?:/|$)"
    r"|^/api/(?:workflow-runs|memories/export|agents/summary)(?:/|$)"
)
# An ID with a generic property name immediately below a conversation/thread collection.
ID_SEGMENT = re.compile(r"/(?:conversations|threads)/\{([^}]+)\}(?:/|$)")


# Personal agent metadata can carry counts and timestamps even when its schema
# contains no conversation identifier. Register only these GET projections.
AGENT_ACTIVITY = {
    ("GET", "/api/agents"),
    ("GET", "/api/agents/{agent_id}"),
    ("GET", "/api/agents/summary"),
}
ROOM_USAGE = ("GET", "/api/rooms/{room_id}/usage")
ROOM_COMMAND = ("POST", "/api/rooms/{room_id}/commands")
ROOM_SURFACES = {
    ("GET", "/api/rooms/{room_id}/authors"): "current-room-roster",
    ("GET", "/api/rooms/{room_id}/office-roster"): "current-office-roster",
    ("GET", "/api/rooms/{room_id}/office-collaboration"): "recipient-office-collaboration",
    ("GET", "/api/rooms/{room_id}/authors/{kind}/{member_id}/avatar"): "current-room-avatar",
    ("GET", "/api/rooms/{room_id}/agents/{agent_id}/appearance"): "current-agent-appearance",
    ("PUT", "/api/rooms/{room_id}/agents/{agent_id}/appearance"): "edit-agent-appearance",
    ("GET", "/api/rooms/{room_id}/snapshot"): "room-timeline",
    ("GET", "/api/rooms/{room_id}/history"): "room-timeline",
    ("GET", "/api/rooms/{room_id}/assignments"): "recipient-active-assignments",
    ("GET", "/api/rooms/{room_id}/agents/{agent_id}/assignments"): "recipient-agent-history",
    ("GET", "/api/rooms/{room_id}/work-items"): "recipient-work-list",
    ("POST", "/api/rooms/{room_id}/read"): "recipient-read-position",
    ("GET", "/api/rooms/{room_id}/ag-ui"): "observe-room",
    ("GET", "/api/rooms/{room_id}/assignments/{assignment_id}/snapshot"): "assignment-detail",
    (
        "GET",
        "/api/rooms/{room_id}/assignments/{assignment_id}/office-record",
    ): "recipient-office-record",
    ("GET", "/api/rooms/{room_id}/assignments/{assignment_id}/ag-ui"): "observe-assignment",
    ("GET", "/api/rooms/{room_id}/files"): "room-file-list",
    ("POST", "/api/rooms/{room_id}/files"): "register-room-file",
    ("GET", "/api/rooms/{room_id}/files/candidates"): "requester-candidates",
    ("GET", "/api/rooms/{room_id}/files/candidates/{version_id}/preview"): "requester-candidate",
    ("POST", "/api/rooms/{room_id}/files/candidates/{version_id}/publish"): "publish-candidate",
    ("DELETE", "/api/rooms/{room_id}/files/{version_id}"): "revoke-room-file",
    ("GET", "/api/rooms/{room_id}/files/{version_id}/download"): "published-room-file",
    ("GET", "/api/rooms/{room_id}/files/{version_id}/preview"): "published-room-file",
    ("POST", "/api/rooms/{room_id}/files/{version_id}/rename"): "rename-room-file",
}
AUDIT_ACTIVITY = {
    ("GET", "/api/audit-events"),
    ("GET", "/api/credentials/{credential_id}/audit-logs"),
    ("GET", "/api/orgs/{org_id}/audit-events"),
    ("GET", "/api/tenants/{tenant_id}/audit-events"),
}

# In addition to the native command, the directory and ACL routes accept these writes.
ROOM_MANAGEMENT_WRITES = {
    ("POST", "/api/rooms/{room_id}/automations"),
    ("POST", "/api/rooms/{room_id}/automations/{automation_id}/stop"),
    ("POST", "/api/rooms"),
    ("PATCH", "/api/rooms/{room_id}"),
    ("DELETE", "/api/rooms/{room_id}"),
    ("POST", "/api/rooms/{room_id}/archive"),
    ("POST", "/api/rooms/{room_id}/restore"),
    ("POST", "/api/rooms/{room_id}/agents"),
    ("PATCH", "/api/rooms/{room_id}/agents/{agent_id}"),
    ("DELETE", "/api/rooms/{room_id}/agents/{agent_id}"),
    ("POST", "/api/resources/room/{resource_id}/grants"),
    ("POST", "/api/resources/room/{resource_id}/transfer"),
}


def is_room_management(path: str) -> bool:
    return path == "/api/rooms" or path.startswith(("/api/rooms/", "/api/resources/room/"))


def room_management_writes(app: FastAPI) -> set[Operation]:
    return {
        (method, route.path_format)
        for route in app.routes
        if isinstance(route, APIRoute) and is_room_management(route.path_format)
        for method in route.methods & {"POST", "PUT", "PATCH", "DELETE"}
    }


def room_reads(app: FastAPI) -> set[str]:
    return {
        route.path_format
        for route in app.routes
        if isinstance(route, APIRoute)
        and is_room_management(route.path_format)
        and "GET" in route.methods
    }


# Include binary, opaque, and identifier-free responses as well as typed projections.
ROOM_READ_PATHS = {
    "/api/rooms/{room_id}/automations",
    "/api/rooms/{room_id}/automations/agents",
    "/api/rooms/{room_id}/automations/agents/{agent_id}/connections",
    "/api/rooms/{room_id}/automations/occurrences",
    "/api/rooms",
    "/api/rooms/{room_id}",
    "/api/rooms/{room_id}/agent-candidates",
    "/api/rooms/{room_id}/governance",
    "/api/rooms/{room_id}/participants",
    "/api/resources/room/{resource_id}/access",
    "/api/resources/room/{resource_id}/grants",
    "/api/resources/room/{resource_id}/grants/{grant_id}/projection",
    ROOM_USAGE[1],
    *(path for method, path in ROOM_SURFACES if method == "GET"),
}


def registered_worker_callbacks(
    app: FastAPI, forbidden: Iterable[Callable[..., object]]
) -> set[Operation]:
    """Inspect the registered callback objects, including Depends behind aliases.

    The system-entry matrix also checks application callers of these internal
    functions. This guard catches callables registered directly by a router or
    factory without depending on a route path or the import name.
    """
    workers = {id(inspect.unwrap(fn)) for fn in forbidden}
    found: set[Operation] = set()
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        pending = [route.dependant]
        while pending:
            dependency = pending.pop()
            pending.extend(dependency.dependencies)
            callback = dependency.call
            while isinstance(callback, partial):
                callback = callback.func
            if callable(callback) and id(inspect.unwrap(callback)) in workers:
                found.update((method, route.path_format) for method in route.methods)
                break
    return found


def is_id(name: str) -> bool:
    return bool(ID_NAME.search(name.replace("_", "").replace("-", "")))


def _any_field(_name: str) -> bool:
    return True


def is_room_execution_id(name: str) -> bool:
    normalized = name.replace("_", "").replace("-", "").lower()
    return is_id(name) or normalized.endswith(
        (
            "runid",
            "runids",
            "bindingid",
            "bindingids",
            "checkpointid",
            "checkpointids",
            "inputid",
            "inputids",
            "deliverykey",
            "journalseq",
            "originid",
            "traceid",
            "answertoken",
        )
    )


def identifier_paths(
    schema: Schema,
    definitions: Mapping[str, Schema],
    prefix: str,
    visiting: frozenset[str] = frozenset(),
    match: Callable[[str], bool] = is_id,
) -> Iterator[str]:
    """Walk only wire fields, following component refs, alternatives, and arrays."""
    reference = schema.get("$ref")
    if reference:
        name = reference.rsplit("/", 1)[-1]
        if name not in visiting:
            yield from identifier_paths(
                definitions[name], definitions, prefix, visiting | {name}, match
            )
    properties = schema.get("properties", {})
    for name, field in properties.items():
        path = f"{prefix}.{name}"
        if match(name):
            yield path
        if name == "id" and "conversation" in properties.get("kind", {}).get("enum", []):
            yield f"{path}[kind=conversation]"
        yield from identifier_paths(field, definitions, path, visiting, match)
    for key in ("allOf", "oneOf", "anyOf"):
        for branch in schema.get(key, []):
            yield from identifier_paths(branch, definitions, prefix, visiting, match)
    for key, suffix in (("items", "[]"), ("additionalProperties", ".*")):
        child = schema.get(key)
        if isinstance(child, dict):
            yield from identifier_paths(child, definitions, prefix + suffix, visiting, match)


def raw_body_ids(endpoint: Any, body_params: set[str]) -> Iterator[str]:
    """A plain dict body has no OpenAPI properties (e.g. the Dify thread adapter)."""
    if not body_params:
        return
    tree = ast.parse(dedent(inspect.getsource(inspect.unwrap(endpoint))))

    def keys(node: ast.expr) -> list[str]:
        match node:
            case ast.Name(id=name) if name in body_params:
                return ["body"]
            case ast.Subscript(value=parent, slice=ast.Constant(value=str(key))):
                pass
            case ast.Call(
                func=ast.Attribute(value=parent, attr="get"),
                args=[ast.Constant(value=str(key)), *_],
            ):
                pass
            case _:
                return []
        start = keys(parent)
        return [*start, key] if start else []

    for node in ast.walk(tree):
        if isinstance(node, (ast.Call, ast.Subscript)):
            path = keys(node)
            if len(path) > 1 and is_id(path[-1]):
                yield ".".join(path)


def opaque_controls() -> dict[Operation, set[str]]:
    """Typed app-level envelopes carried inside open-ended protocol properties."""
    from app.routers.conversation_gate_http import AG_UI_SUBMIT
    from app.schemas.chat_resource_context import (
        PUBLIC_RESOURCE_CONTEXT_KEY,
        ChatResourceReference,
    )
    from app.services.ag_ui_control_commands import _CONTROL
    from app.services.ag_ui_start_input import _StartControls

    ag_ui_inputs: set[str] = set()
    for schema in (_StartControls.model_json_schema(), _CONTROL.json_schema()):
        ag_ui_inputs.update(
            identifier_paths(schema, schema.get("$defs", {}), "body.forwardedProps.moldy")
        )
    reference = ChatResourceReference.model_json_schema()
    queue_inputs = set(
        identifier_paths(
            reference, reference.get("$defs", {}), f"body.input.{PUBLIC_RESOURCE_CONTEXT_KEY}[]"
        )
    )
    return {
        ("POST", AG_UI_SUBMIT): ag_ui_inputs,
        ROOM_COMMAND: {"body.forwardedProps.moldy"},
        ("PATCH", "/api/conversations/{conversation_id}/run-inputs/{input_id}"): queue_inputs,
    }


def discover(app: FastAPI) -> dict[Operation, frozenset[str]]:
    routes = [copy(route) for route in app.routes if isinstance(route, APIRoute)]
    for route in routes:
        route.include_in_schema = True
    document = get_openapi(title=app.title, version=app.version, routes=routes)
    definitions = document.get("components", {}).get("schemas", {})
    envelopes = opaque_controls()
    entries: dict[Operation, frozenset[str]] = {}
    for route in routes:
        path = route.path_format
        body = {param.name for param in route.dependant.body_params}
        raw_ids = set(raw_body_ids(route.endpoint, body))
        for method in route.methods:
            key = (method, path)
            operation = document["paths"][path][method.lower()]
            inputs = raw_ids | envelopes.get(key, set())
            segment = ID_SEGMENT.search(path)
            for param in operation.get("parameters", []):
                name = param["name"]
                if (
                    key in ROOM_SURFACES
                    or key == ROOM_COMMAND
                    or is_id(name)
                    or (key in AUDIT_ACTIVITY and name == "run_id")
                    or (param["in"] == "path" and segment and name == segment[1])
                ):
                    inputs.add(f"{param['in']}.{name}")
            for media in operation.get("requestBody", {}).get("content", {}).values():
                match_field = is_room_execution_id if key == ROOM_COMMAND else is_id
                if key in ROOM_SURFACES:
                    match_field = _any_field
                inputs.update(
                    identifier_paths(media["schema"], definitions, "body", match=match_field)
                )
            if key == ("POST", "/api/rooms/{room_id}/files"):
                if any(
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "stream"
                    for call in ast.walk(ast.parse(dedent(inspect.getsource(route.endpoint))))
                ):
                    inputs.add("body.bytes")
            if (
                RELATED.search(path)
                or key in AGENT_ACTIVITY | AUDIT_ACTIVITY
                or key == ROOM_USAGE
                or key in ROOM_SURFACES
            ):
                inputs.add("related")
            room_route = is_room_management(path)
            if not inputs or room_route:
                # Discover extra indirect surfaces even when the API is in a different
                # domain (e.g. workflow launches or a new memory projection).
                # A Room projection may leak a physical run without naming its conversation.
                match = is_room_execution_id if room_route else is_id
                for status, response in operation["responses"].items():
                    if not status.startswith("2"):
                        continue
                    for media in response.get("content", {}).values():
                        ids = identifier_paths(
                            media.get("schema", {}), definitions, "response", match=match
                        )
                        if room_route:
                            inputs.update(ids)
                        elif any(ids):
                            inputs.add("related")
            if inputs:
                entries[key] = frozenset(inputs)
    return entries


@dataclass(frozen=True)
class Entry:
    method: str
    path: str
    inputs: frozenset[str]
    room: str

    @property
    def operation(self) -> Operation:
        return self.method, self.path


def reviewed() -> list[Entry]:
    with SNAPSHOT.open(encoding="utf-8", newline="") as source:
        return [
            Entry(row["method"], row["path"], frozenset(row["inputs"].split(",")), row["room"])
            for row in csv.DictReader(source, delimiter="\t")
        ]


def differences(found: Mapping[Operation, frozenset[str]], rows: Iterable[Entry]) -> list[str]:
    """Compare both directions. Moving an input or dropping a route requires review."""
    remaining = dict(found)
    errors: list[str] = []
    for row in rows:
        inputs = remaining.pop(row.operation, None)
        if inputs != row.inputs:
            errors.append(f"{row.operation}: reviewed {sorted(row.inputs)}, discovered {inputs}")
    errors.extend(
        f"{key}: unreviewed {sorted(inputs)}" for key, inputs in sorted(remaining.items())
    )
    return errors


APPROVALS = {
    ("GET", "/api/approvals"): "decider-list",
    ("GET", "/api/approvals/pending-count"): "decider-count",
    ("POST", "/api/approvals/{approval_id}/decision"): "decider-bound-resume",
}
INDIRECT_EXPECTATIONS = {"omit-room", "deny-related-row", "separate-resource"}


def accepts_expectation(row: Entry) -> bool:
    """The exception for the approval inbox cannot be copied to another route."""
    response_ids = {path for path in row.inputs if path.startswith("response")}
    timeline = ROOM_SURFACES.get(row.operation) in {"room-timeline", "assignment-detail"}
    timeline_refs = {"response.messages[].threadId", "response.items[].answer.answerToken"}
    if row.operation == ("GET", "/api/rooms/{room_id}/history"):
        timeline_refs.add("response.threadId")
    expected_refs = timeline_refs if timeline else set()
    if row.operation in {
        ("GET", "/api/rooms/{room_id}/work-items"),
        ("GET", "/api/rooms/{room_id}/assignments"),
        ("GET", "/api/rooms/{room_id}/agents/{agent_id}/assignments"),
    }:
        expected_refs = {"response.items[].thread_id"}
    if row.operation == ("GET", "/api/rooms/{room_id}/work-items"):
        expected_refs.add("response.items[].routing_choices.existing_thread.thread_id")
    if response_ids != expected_refs:
        return False
    if expected := APPROVALS.get(row.operation):
        return row.room == expected
    if row.operation == ROOM_USAGE:
        return row.room == "requester-usage"
    if row.operation == ROOM_COMMAND:
        return row.room == "admitted-room-command"
    if expected := ROOM_SURFACES.get(row.operation):
        return row.room == expected
    if row.operation in AUDIT_ACTIVITY:
        return row.room == "safe-room-audit"
    if row.operation in AGENT_ACTIVITY or row.operation == ("GET", "/api/approvals/runs"):
        return row.room == "omit-room"
    if row.path.startswith("/v1/"):
        return row.room == "api-thread-only"
    if row.operation == ("GET", "/api/artifacts"):
        return row.room == "deny-filter-and-omit"
    if row.inputs - {"related"}:
        return row.room == "deny-room-id"
    if row.path.startswith("/api/notifications"):
        return row.room == "recipient-projection"
    return row.room in INDIRECT_EXPECTATIONS
