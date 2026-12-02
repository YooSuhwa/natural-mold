"""Extract the Rooms entry contract from registered FastAPI operations, including hidden routes.

Run this through backend/tests/rooms/test_entry_inventory.py. Only inputs and selected
private projections are examined. A response-only ID never becomes a caller-supplied ID.
The TSV contains the intended behavior for room conversations, to exercise in phase 3-2.
"""

from __future__ import annotations

import ast
import csv
import inspect
import re
from collections.abc import Iterable, Iterator, Mapping
from copy import copy
from dataclasses import dataclass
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


def is_id(name: str) -> bool:
    return bool(ID_NAME.search(name.replace("_", "").replace("-", "")))


def identifier_paths(
    schema: Schema,
    definitions: Mapping[str, Schema],
    prefix: str,
    visiting: frozenset[str] = frozenset(),
) -> Iterator[str]:
    """Walk only wire fields, following component refs, alternatives, and arrays."""
    reference = schema.get("$ref")
    if reference:
        name = reference.rsplit("/", 1)[-1]
        if name not in visiting:
            yield from identifier_paths(definitions[name], definitions, prefix, visiting | {name})
    properties = schema.get("properties", {})
    for name, field in properties.items():
        path = f"{prefix}.{name}"
        if is_id(name):
            yield path
        if name == "id" and "conversation" in properties.get("kind", {}).get("enum", []):
            yield f"{path}[kind=conversation]"
        yield from identifier_paths(field, definitions, path, visiting)
    for key in ("allOf", "oneOf", "anyOf"):
        for branch in schema.get(key, []):
            yield from identifier_paths(branch, definitions, prefix, visiting)
    for key, suffix in (("items", "[]"), ("additionalProperties", ".*")):
        child = schema.get(key)
        if isinstance(child, dict):
            yield from identifier_paths(child, definitions, prefix + suffix, visiting)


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
    from app.schemas.chat_resource_context import PUBLIC_RESOURCE_CONTEXT_KEY, ChatResourceReference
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
                if is_id(name) or (param["in"] == "path" and segment and name == segment[1]):
                    inputs.add(f"{param['in']}.{name}")
            for media in operation.get("requestBody", {}).get("content", {}).values():
                inputs.update(identifier_paths(media["schema"], definitions, "body"))
            if RELATED.search(path):
                inputs.add("related")
            if not inputs:
                # Discover extra indirect surfaces even when the API is in a different
                # domain (e.g. workflow launches or a new memory projection).
                for status, response in operation["responses"].items():
                    if not status.startswith("2"):
                        continue
                    for media in response.get("content", {}).values():
                        if any(identifier_paths(media.get("schema", {}), definitions, "response")):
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
    if expected := APPROVALS.get(row.operation):
        return row.room == expected
    if row.path.startswith("/v1/"):
        return row.room == "api-thread-only"
    if row.operation == ("GET", "/api/artifacts"):
        return row.room == "deny-filter-and-omit"
    if row.inputs - {"related"}:
        return row.room == "deny-room-id"
    if row.path.startswith("/api/notifications") or row.operation == ("GET", "/api/approvals/runs"):
        return row.room == "recipient-projection"
    return row.room in INDIRECT_EXPECTATIONS
