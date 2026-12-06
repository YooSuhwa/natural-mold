"""Review the wire fields the native Room command parser accepts inside forwardedProps."""

from collections.abc import Iterator
from typing import Any


def _fields(schema: dict[str, Any], definitions: dict[str, Any], prefix: str = "") -> Iterator[str]:
    if reference := schema.get("$ref"):
        yield from _fields(definitions[reference.rsplit("/", 1)[1]], definitions, prefix)
        return
    if "discriminator" in schema:
        key = schema["discriminator"]["propertyName"]
        for value, model in _tagged_models(schema, definitions):
            yield from _fields(model, definitions, f"{prefix}[{key}={value}]")
        return
    if schema.get("type") == "object" and schema.get("additionalProperties") is not False:
        yield f"{prefix}.*"
    for name, child in schema.get("properties", {}).items():
        path = f"{prefix}.{name}" if prefix else name
        yield path
        yield from _fields(child, definitions, path)
    if "items" in schema:
        yield from _fields(schema["items"], definitions, prefix + "[]")
    for kind in ("allOf", "anyOf", "oneOf"):
        for alternative in schema.get(kind, ()):
            yield from _fields(alternative, definitions, prefix)


def _tagged_models(
    schema: dict[str, Any], definitions: dict[str, Any]
) -> Iterator[tuple[str, dict[str, Any]]]:
    def variants(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
        if "$ref" in node:
            yield from variants(definitions[node["$ref"].rsplit("/", 1)[1]])
        elif "anyOf" in node or "oneOf" in node:
            for alternative in node.get("anyOf", node.get("oneOf", [])):
                yield from variants(alternative)
        else:
            yield node

    # A Pydantic named union can map every discriminator value to the same union reference.
    # Match the literal on the actual reachable model, not the fields of all its siblings.
    key = schema["discriminator"]["propertyName"]
    for value, ref in schema["discriminator"]["mapping"].items():
        matching = [
            model
            for model in variants({"$ref": ref})
            if model.get("properties", {}).get(key, {}).get("const") == value
        ]
        if len(matching) != 1:
            raise ValueError(f"Room control {key}={value} must resolve to one model")
        yield value, matching[0]


def command_fields(schema: dict[str, Any]) -> dict[str, set[str]]:
    definitions = schema["$defs"]
    if schema["discriminator"]["propertyName"] != "operation":
        raise ValueError("Room commands must be discriminated by operation")
    return {
        value: set(_fields(model, definitions))
        for value, model in _tagged_models(schema, definitions)
    }


# A change inside one command must be reviewed even if a sibling already accepts the same field.
_COMMON = {"operation", "clientRequestId"}
_REVISION = {"messageId", "expectedVersion"}
_TASK = {"taskId", "expectedAssignmentId"}
COMMAND_FIELDS = {
    "room_post": _COMMON
    | {
        "text",
        "audience",
        "recipientIds",
        "recipientIds[].kind",
        "recipientIds[].id",
        "replyToMessageId",
        "fileVersionIds",
        "resultFileFormat",
        "requestAgent",
        "aggregateAgentId",
        "builderReturnSessionId",
    },
    "room_close_request": _COMMON | {"taskId", "decision"},
    "room_edit": _COMMON | _REVISION | {"text"},
    "room_delete": _COMMON | _REVISION,
    "room_hide": _COMMON | _REVISION | {"reason"},
    "room_metadata": _COMMON | {"field", "expectedVersion", "text"},
    "room_instructions": _COMMON | {"expectedVersion", "fileVersionIds", "text"},
    "room_followup": _COMMON | {"assignmentId", "text"},
    "room_answer": _COMMON
    | {
        "assignmentId",
        "waitId",
        "answerToken",
        "answer",
        "answer[kind=text].kind",
        "answer[kind=text].text",
        "answer[kind=option].kind",
        "answer[kind=option].optionIndex",
        "answer[kind=options].kind",
        "answer[kind=options].optionIndices",
        "answer[kind=connection].kind",
        "answer[kind=connection].action",
        "answer[kind=connection].attempt",
    },
    "room_cancel": _COMMON | {"assignmentId"},
    "room_retry": _COMMON | _REVISION | {"assignmentId"},
    "room_assign": _COMMON
    | _TASK
    | {
        "agentId",
        "handoff",
        "planToken",
        "handoff.purpose",
        "handoff.resultId",
        "handoff.version",
        "handoff.materials",
        "handoff.materials[].resultId",
        "handoff.materials[].version",
    },
    "room_confirm": _COMMON | _TASK | {"decision"},
    "room_decide_assignment": _COMMON | _TASK | {"proposalId", "decision"},
    "room_publish": _COMMON | {"assignmentId", "resultId", "expectedVersion"},
}
