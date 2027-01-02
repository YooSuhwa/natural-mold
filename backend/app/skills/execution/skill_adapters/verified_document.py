"""Build a checked document from the draft the user approved, in the document engine."""

import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException

from app.agent_runtime.personal_sandbox_document import read_input
from app.agent_runtime.sandbox_contract import SkillSandboxError
from app.marketplace.skill_runtime import SkillToolContext
from app.services import verified_skill
from app.services.artifacts import office_generation
from app.services.execution_contract.identity import ContractError
from app.skills.execution.execution_plans import Target, fingerprint, require

_SCRIPT = "scripts/prepare.py"
_LIMIT = 24576


@dataclass(frozen=True)
class Draft:
    kind: str
    name: str
    text: str


def handles(slug: str, cmd: tuple[str, ...], tree: dict[str, bytes]) -> bool:
    return (
        slug == verified_skill.SLUG
        and cmd[1] == _SCRIPT
        and tree.get(_SCRIPT) == verified_skill.SCRIPT.read_bytes()
    )


def _read(source: str, tree: dict[str, bytes], ctx: SkillToolContext) -> bytes:
    if re.fullmatch(r"examples/(?:report|form|sheet|slides)\.json", source):
        require(source in tree, "tree_changed")
        return tree[source]
    work = re.fullmatch(r"\.moldy-work/([a-zA-Z0-9_-]{1,64}\.json)", source)
    if not work or not ctx.output_dir:
        raise ContractError("command_invalid")
    return read_input(ctx.output_dir, work[1])


async def load(cmd: tuple[str, ...], tree: dict[str, bytes], ctx: SkillToolContext) -> Draft:
    require(len(cmd) == 4 and cmd[2] == "--input", "command_invalid")
    if not ctx.document_publisher or ctx.requires_sandbox:
        raise ContractError("engine_unavailable")
    source = cmd[3].removeprefix(f"/conversations/{ctx.thread_id}/")
    try:
        raw = await asyncio.to_thread(_read, source, tree, ctx)
        require(len(raw) <= _LIMIT, "draft_incomplete")
        text = json.dumps(json.loads(raw.decode("utf-8-sig")), ensure_ascii=False)
        kind, body = verified_skill.parse(text)
        if isinstance(body, office_generation.OfficeRequest):
            office_generation.prepare(body)
            require(office_generation.charts_enabled(body), "engine_unavailable")
    except (SkillSandboxError, ValueError, RecursionError, HTTPException) as exc:
        absent = isinstance(exc.__cause__, FileNotFoundError)
        raise ContractError("input_missing" if absent else "draft_incomplete") from exc
    return Draft(kind, f"{body.title}.{kind}", text)


async def run(target: Target, root: Path, ctx: SkillToolContext) -> str:
    draft = await load(target.argv, target.files or {}, ctx)
    require(fingerprint(draft.text) == target.evidence["working_input"], "version_conflict")
    if not ctx.document_publisher or not ctx.goal_sandbox_run_id:
        raise ContractError("engine_unavailable")
    reply = await ctx.document_publisher(root, ctx.goal_sandbox_run_id, draft.text)
    return reply if reply.startswith("Error:") else json.loads(reply)["file"]
