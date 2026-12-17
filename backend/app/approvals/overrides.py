"""Agent lock serializes approval-only edits with full policy saves."""

from dataclasses import replace

from app.agent_runtime.runtime_policy import (
    ToolApprovalPolicyV1,
    resolve_runtime_policy,
    runtime_policy_to_json,
)
from app.models.skill_execution import ApprovalOverride


async def read(db, context, agent_id):
    return await db.get(
        ApprovalOverride, (context.tenant_id, context.org_id, agent_id), populate_existing=True
    )


def overlay(settings, row):
    if row is None:
        return settings
    raw = (settings or ToolApprovalPolicyV1()).model_dump(mode="json", exclude_none=True)
    for key, value in row.changes.items():
        section = "paths" if key.startswith("path:") else "tools"
        name = key.removeprefix("path:")
        if value is None:
            raw[section].pop(name, None)
        else:
            raw[section][name] = value
    merged = ToolApprovalPolicyV1.model_validate(raw)
    return None if merged.is_default else merged


async def snapshot(db, context, agent_id, base):
    row = await read(db, context, agent_id)
    if not row:
        return base
    settings = overlay(base.effective.tool_approval, row)
    effective = base.effective.model_copy(update={"tool_approval": settings})
    return replace(resolve_runtime_policy(runtime_policy_to_json(effective)), source=base.source)


async def write(db, context, agent_id, row, changes):
    if row is None:
        row = ApprovalOverride(
            tenant_id=context.tenant_id,
            org_id=context.org_id,
            agent_id=agent_id,
            revision=0,
            changes={},
        )
        db.add(row)
    row.changes = {**row.changes, **changes}
    row.revision += 1
    await db.flush()
    return row


def flatten(raw):
    raw = ToolApprovalPolicyV1.model_validate(raw or {}).model_dump(mode="json", exclude_none=True)
    return {
        **(raw or {}).get("tools", {}),
        **{"path:" + k: v for k, v in (raw or {}).get("paths", {}).items()},
    }


async def sync(db, context, agent_id, before, after):
    old, new = flatten(before), flatten(after)
    changed = {k: new.get(k) for k in old.keys() | new.keys() if old.get(k) != new.get(k)}
    await write(db, context, agent_id, await read(db, context, agent_id), changed)
