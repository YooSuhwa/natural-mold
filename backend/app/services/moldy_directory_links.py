"""Keep directory routes on the owning run, outside protected tool text."""

from uuid import UUID

from app.conversation_gate.private_inputs import web_tool_call_id
from app.models.conversation_run import ConversationRun
from app.schemas.ag_ui_snapshot import SnapshotAgentResult
from app.services.ag_ui_request_digest import ag_ui_request_digest

_RECEIPTS = "moldy_directory_links"
_ROUTE_FIELDS = frozenset({"id", "url", "agent_url", "matching_conversation"})


def candidate(row: dict, kind: str) -> SnapshotAgentResult:
    """Accept only the two canonical directory paths produced by candidate search."""
    direct = kind == "agent"
    name = row.get("name" if direct else "agent_name")
    url = row.get("url" if direct else "agent_url")
    origin = row.get("matching_conversation" if direct else "url")
    if (
        kind not in ("agent", "conversation")
        or row.get("kind") != kind
        or not isinstance(url, str)
        or not isinstance(name, str)
    ):
        raise ValueError
    agent = UUID(url.removeprefix("/agents/"))
    if url != f"/agents/{agent}":
        raise ValueError
    cid = None
    if not direct or origin is not None:
        if not isinstance(origin, str):
            raise ValueError
        cid = UUID(origin.removeprefix(f"{url}/conversations/"))
        if origin != f"{url}/conversations/{cid}":
            raise ValueError
    return SnapshotAgentResult(name=name, agent_id=agent, conversation_id=cid)


def _key(run: ConversationRun, kind: str, call_id: str) -> str:
    return ag_ui_request_digest([str(run.id), kind, call_id])


def _binding(key: str, candidates: list[SnapshotAgentResult]) -> str:
    return ag_ui_request_digest([key, [c.model_dump(mode="json") for c in candidates]])


def for_model(run: ConversationRun, kind: str, result: dict) -> dict:
    """Split only managed server results, keeping labels and descriptions under inspection."""
    items = result["items"]
    if not items or kind not in ("agent", "selected", "conversation"):
        return result
    call_id = web_tool_call_id(run.tenant_id)
    if not call_id or not any(i["kind"] in ("agent", "conversation") for i in items):
        return result
    visible = [
        {k: v for k, v in row.items() if k not in _ROUTE_FIELDS}
        if row["kind"] in ("agent", "conversation")
        else row
        for row in items
    ]
    projected = {**result, "items": visible, "links_in_app": True}
    if kind == "selected" or result.get("explicit") or not 1 <= len(items) <= 5:
        return projected
    try:
        candidates = [candidate(row, kind) for row in items]
    except ValueError:
        return projected
    key = _key(run, kind, call_id)
    meta = run.metadata_json or {}
    receipts = meta.get(_RECEIPTS, [])
    record = {
        "key": key,
        "binding": _binding(key, candidates),
        "targets": [c.model_dump(mode="json", exclude={"name"}) for c in candidates],
    }
    if isinstance(receipts, list) and record not in receipts:
        run.metadata_json = {**meta, _RECEIPTS: [*receipts[-15:], record]}
    return projected


def restore(
    run: ConversationRun, kind: str, call_id: str, data: dict, rows: list
) -> list[SnapshotAgentResult]:
    """Resolve the same turn's links. The caller must recheck current visibility."""
    key = _key(run, kind, call_id)
    receipts = (run.metadata_json or {}).get(_RECEIPTS, [])
    if (
        not isinstance(receipts, list)
        or len(receipts) > 16
        or not all(isinstance(r, dict) for r in receipts)
    ):
        return []
    matches = [r for r in receipts if r.get("key") == key]
    if not receipts and "links_in_app" not in data:
        return [candidate(row, kind) for row in rows]
    if data.get("links_in_app") is not True or len(matches) != 1:
        return []
    targets = matches[0].get("targets")
    if not isinstance(targets, list) or len(targets) != len(rows):
        return []
    candidates = []
    for row, target in zip(rows, targets, strict=True):
        if (
            not isinstance(target, dict)
            or set(target) - {"agent_id", "conversation_id"}
            or row.get("kind") != kind
            or _ROUTE_FIELDS.intersection(row)
        ):
            return []
        name = row.get("name" if kind == "agent" else "agent_name")
        candidates.append(SnapshotAgentResult.model_validate({**target, "name": name}))
    return candidates if matches[0].get("binding") == _binding(key, candidates) else []
