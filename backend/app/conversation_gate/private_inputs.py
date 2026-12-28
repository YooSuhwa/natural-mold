"""Single-call private arguments released only by the reviewer.

Only an authenticated pending interrupt can add a value to the private delivery.
The graph sees only placeholders or a reference. Each value is consumed once against
the original tool, call, company, arguments and destination before transport.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from typing import Any, Final
from uuid import UUID

from email_validator import EmailNotValidError, validate_email
from langchain_core.messages import HumanMessage
from langgraph.types import interrupt
from pydantic import TypeAdapter

from app.authz.org_context import OrgContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.tool_tickets import LETTERS as _LETTERS
from app.conversation_gate.tool_tickets import MARKER, recover, source_key
from app.conversation_gate.web_content import NO_IDS, ServerIds, checked_json
from app.guardrails.middleware import Guard

type PrivateInputs = dict[str, dict[str, str]]
_private_schema = TypeAdapter(PrivateInputs)


def read_delivery(data: object) -> PrivateInputs:
    try:
        values = _private_schema.validate_python(data, strict=True)
    except ValueError:
        raise GateRejected(GateReason.INVALID_ADMISSION) from None
    if any(
        not re.fullmatch("[g-v]{32}", ref)
        or set(item) != {"binding", "value"}
        or not re.fullmatch("[g-v]{64}", item["binding"])
        for ref, item in values.items()
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return values


_delivery: ContextVar[PrivateInputs | None] = ContextVar("reviewed_inputs", default=None)
_call: ContextVar[tuple[GatePolicy, Guard | None, str] | None] = ContextVar(
    "protected_call", default=None
)
_FIELDS = {"confirm_gmail_recipient": "to", "confirm_contact_search": "query"}
_CONTACTS = {
    "search_contacts",
    "contacts_search",
    "contact_search",
    "lookup_contact",
    "find_contacts",
    "searchContacts",
}
_source: ContextVar[tuple[str, set[str]] | None] = ContextVar("private_source", default=None)


@contextmanager
def delivery_scope(values: PrivateInputs) -> Iterator[None]:
    token = _delivery.set(values)
    try:
        yield
    finally:
        _delivery.reset(token)


def web_tool_call_id(tenant_id: UUID | None) -> str | None:
    """Return only the active web tool identifier, never private arguments."""
    current = _call.get()
    if current is None or current[0].mode == "off":
        return None
    if not tenant_id or tenant_id != current[0].tenant_id or not current[2]:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return current[2]


@contextmanager
def tool_scope(
    policy: GatePolicy, blocks: Guard | None, call_id: str, messages: Any = ()
) -> Iterator[None]:
    """Inside a delegated call the placeholders still belong to the person's own message."""
    source = _source.get()
    if _call.get() is None and policy.surface == "web_chat":
        human = next(
            (
                m
                for m in reversed(messages)
                if isinstance(m, HumanMessage) and MARKER.search(m.text)
            ),
            None,
        )
        if human and human.id:
            with suppress(ValueError):
                source = (source_key(human.id), set(MARKER.findall(human.text)))
    origin = _source.set(source)
    token = _call.set((policy, blocks, call_id) if policy.surface == "web_chat" else None)
    try:
        yield
    finally:
        _call.reset(token)
        _source.reset(origin)


def _validate(field: str, value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 254
        or re.search(r"[\x00-\x1f\x7f\[\]<>]", value)
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    value = value.strip()
    if field == "to" or "@" in value:
        try:
            validate_email(value, check_deliverability=False, allow_smtputf8=False)
        except EmailNotValidError:
            raise GateRejected(GateReason.INVALID_ADMISSION) from None
        if not value.isascii():
            raise GateRejected(GateReason.INVALID_ADMISSION)
    elif not (
        re.fullmatch(r"[A-Za-z가-힣一-龥][A-Za-z가-힣一-龥 .'-]{0,79}", value)
        or (
            re.fullmatch(r"\+?[0-9(). -]{3,30}", value)
            and 3 <= sum(c.isdigit() for c in value) <= 15
        )
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return value


_REVIEWED_EDITS: Final[ServerIds] = {
    "decisions": {"edited_action": {"args": lambda args: isinstance(args, dict)}}
}


def private_binding(pending: Any) -> str | None:
    configs = pending.get("review_configs") if isinstance(pending, dict) else None
    if not isinstance(configs, list) or len(configs) != 1 or not isinstance(configs[0], dict):
        return None
    return configs[0].get("private_binding") or None


async def split_answer(
    policy: GatePolicy,
    pending: dict[str, Any],
    response: dict[str, Any],
    private: PrivateInputs,
    *,
    context: OrgContext | None = None,
    conversation_id: UUID | None = None,
    tickets: str | None = None,
) -> dict[str, Any]:
    binding = private_binding(pending)
    safe = await checked_json(
        policy, response, direction="ingress", ids=NO_IDS if binding else _REVIEWED_EDITS
    )
    if not binding:
        return safe
    [config] = pending["review_configs"]
    [action] = pending["action_requests"]
    [choice] = response["decisions"]
    if choice["type"] == "reject":
        return safe
    if action["name"] == "confirm_private_arguments":
        if (
            policy.surface != "web_chat"
            or choice["type"] != "approve"
            or not re.fullmatch("[g-v]{64}", binding)
            or not config.get("private_source")
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        values = recover(
            policy,
            context,
            conversation_id,
            tickets,
            config["private_source"],
            config["private_labels"],
        )
        for value in values.values():
            await _require_contact_only(policy, value)
        private[binding[:32]] = {
            "binding": binding,
            "value": json.dumps(values, ensure_ascii=False),
        }
        return safe
    field = _FIELDS.get(action["name"])
    if (
        policy.surface != "web_chat"
        or not field
        or choice["type"] != "edit"
        or not re.fullmatch("[g-v]{64}", binding)
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    supplied = choice["edited_action"]["args"]
    if {**supplied, field: action["args"][field]} != action["args"]:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    value = _validate(field, supplied.get(field))
    await _require_contact_only(policy, value)
    reference = secrets.token_hex(16).translate(_LETTERS)
    safe["decisions"][0]["edited_action"]["args"][field] = reference
    private[reference] = {"binding": binding, "value": value}
    return safe


async def _require_contact_only(policy: GatePolicy, value: str) -> None:
    for checked in (
        await checked_json(policy, value, direction="ingress"),
        await checked_json(policy, value, direction="egress"),
    ):
        if checked != value and checked not in {"[전화번호]", "[이메일]", "[이름]", "[주소]"}:
            raise GateRejected(GateReason.POLICY_BLOCKED)


async def _confirm(name: str, identity: list[Any], args: dict[str, str]) -> str | None:
    current = _call.get()
    if current is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    policy, blocks, call_id = current
    field = _FIELDS[name]
    material = json.dumps([str(policy.tenant_id), call_id, name, identity, args], sort_keys=True)
    binding = hashlib.sha256(material.encode()).hexdigest().translate(_LETTERS)
    answer = interrupt(
        {
            "action_requests": [
                {"name": name, "args": await checked_json(policy, args, direction="egress")}
            ],
            "review_configs": [
                {
                    "action_name": name,
                    "allowed_decisions": ["edit", "reject"],
                    "private_binding": binding,
                }
            ],
        }
    )
    [choice] = answer["decisions"]
    if choice["type"] == "reject":
        return None
    private = _delivery.get()
    if choice["type"] != "edit" or not private:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    reference = choice["edited_action"]["args"].get(field)
    entry = private.pop(reference, None)
    if not entry or entry["binding"] != binding:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    value = _validate(field, entry["value"])
    await _require_contact_only(policy, value)
    if blocks and blocks.rules.packs_for("tool_args"):
        results = await blocks.check([value], "tool_args", record=False)
        if any(result.blocked for result in results):
            raise GateRejected(GateReason.POLICY_BLOCKED)
    return value


async def gmail_recipient(
    tool_id: str, credential_id: str, params: dict[str, Any], *, approved: bool = False
) -> str | None:
    if approved or _call.get() is None:
        return _validate("to", params.get("to"))
    return await _confirm(
        "confirm_gmail_recipient",
        [tool_id, credential_id, params],
        {"to": "[이메일]", "subject": params["subject"], "body": params["body"]},
    )


def masked_contact(name: str, payload: dict[str, Any]) -> bool:
    query = payload.get("query")
    return bool(
        _call.get()
        and name in _CONTACTS
        and isinstance(query, str)
        and re.search(r"\[[^\]]+\]", query)
    )


async def contact_query(
    name: str, source: str, identity: list[Any], payload: dict[str, Any]
) -> str | None:
    return await _confirm(
        "confirm_contact_search",
        [name, *identity, payload],
        {"destination": source + " · " + name, "query": payload["query"]},
    )


_contact: ContextVar[tuple[str, str | dict[str, str]] | None] = ContextVar(
    "private_contact_query", default=None
)


@contextmanager
def contact_scope(name: str, value: str | dict[str, str] | None) -> Iterator[None]:
    token = _contact.set((name, value) if value else None)
    try:
        yield
    finally:
        _contact.reset(token)


def current_contact(name: str) -> tuple[GatePolicy, str | dict[str, str]] | None:
    contact = _contact.get()
    current = _call.get()
    if not contact:
        return None
    if not current or contact[0] != name:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return current[0], contact[1]


def _substitute(value: Any, mapping: dict[str, str], *, keys: bool = False) -> Any:
    pattern = re.compile("|".join(re.escape(k) for k in sorted(mapping, key=len, reverse=True)))

    def walk(item: Any) -> Any:
        if isinstance(item, str):
            return pattern.sub(lambda m: mapping[m[0]], item)
        if isinstance(item, dict):
            return {walk(k) if keys else k: walk(v) for k, v in item.items()}
        if isinstance(item, list):
            return [walk(v) for v in item]
        return item

    return walk(value)


def restore(payload: dict[str, Any], values: dict[str, str]) -> dict[str, Any]:
    return _substitute(payload, values) if values else payload


async def scrub(output: Any, values: dict[str, str]) -> Any:
    current = _call.get()
    if not current or not values:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    clean = _substitute(output, {v: k for k, v in values.items()}, keys=True)
    return await checked_json(current[0], clean, direction="egress")


def needs_review(payload: dict[str, Any]) -> bool:
    return bool(_call.get() and MARKER.search(json.dumps(payload, ensure_ascii=False, default=str)))


async def authorize_arguments(
    destination: str, identity: list[Any], payload: dict[str, Any]
) -> dict[str, str] | None:
    """Bind an approval to the exact masked call. Only transport code sees its values."""
    if not needs_review(payload):
        return {}
    current = _call.get()
    source = _source.get()
    if not current or not source:
        return None
    policy, blocks, call_id = current
    arguments = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    labels = sorted(set(MARKER.findall(arguments)))
    if not set(labels) <= source[1]:
        return None
    name = "confirm_private_arguments"
    material = json.dumps(
        [str(policy.tenant_id), call_id, name, identity, source[0], destination, arguments],
        sort_keys=True,
        default=str,
    )
    binding = hashlib.sha256(material.encode()).hexdigest().translate(_LETTERS)
    from app.agent_runtime.protocol_egress import project_and_redact_protocol_data

    public = project_and_redact_protocol_data("tools", {"name": name, "args": payload})["args"]
    shown = json.dumps(public, ensure_ascii=False, sort_keys=True)
    if set(MARKER.findall(shown)) != set(labels):
        return None
    preview = await checked_json(
        policy, {"destination": destination, "arguments": shown}, direction="egress"
    )
    answer = interrupt(
        {
            "action_requests": [{"name": name, "args": preview}],
            "review_configs": [
                {
                    "action_name": name,
                    "allowed_decisions": ["approve", "reject"],
                    "private_binding": binding,
                    "private_source": source[0],
                    "private_labels": labels,
                }
            ],
        }
    )
    [choice] = answer["decisions"]
    if choice["type"] == "reject":
        return None
    private = _delivery.get()
    entry = private.pop(binding[:32], None) if private and choice["type"] == "approve" else None
    if not entry or entry["binding"] != binding:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    values: dict[str, str] = json.loads(entry["value"])
    if sorted(values) != labels:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    for value in values.values():
        await _require_contact_only(policy, value)
    if blocks and blocks.rules.packs_for("tool_args"):
        results = await blocks.check(
            [json.dumps(restore(payload, values), ensure_ascii=False)], "tool_args", record=False
        )
        if any(result.blocked for result in results):
            raise GateRejected(GateReason.POLICY_BLOCKED)
    return values
