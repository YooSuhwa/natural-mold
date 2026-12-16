"""Refresh conversation inputs on each local call and preserve existing artifacts."""

import asyncio
import json
import os
from pathlib import Path, PurePosixPath
from uuid import UUID

from opensandbox import Sandbox
from opensandbox.models.filesystem import MoveEntry, WriteEntry

from app.agent_runtime.goal_sandbox_provider import _EXPORT, _checked, valid_output_name
from app.agent_runtime.personal_sandbox_document import read_private_input
from app.agent_runtime.skill_sandbox import (
    MAX_OUTPUT_TOTAL_BYTES,
    OUTPUT_DIR,
    SANDBOX_UID,
    SkillSandboxError,
    read_outputs,
)


def inputs_for_call(directory: Path, args: list[str]) -> dict[str, bytes]:
    """Match per-call public file visibility. Only copy explicitly named working inputs."""
    files = {name: data for name, data in read_outputs(directory) if valid_output_name(name)}
    total = sum(map(len, files.values()))
    work = PurePosixPath(OUTPUT_DIR, ".moldy-work")
    for arg in args[2:]:
        path = PurePosixPath(arg.partition("=")[2] if arg.startswith("--") else arg)
        if path.parent != work:
            continue
        rel = f".moldy-work/{path.name}"
        if rel in files:
            continue
        data = read_private_input(directory, path.name)
        total += len(data)
        if total > MAX_OUTPUT_TOTAL_BYTES:
            raise SkillSandboxError("Inputs exceed the sandbox transfer limit.")
        files[rel] = data
    return files


async def stage_inputs(sandbox: Sandbox, inputs: dict[str, bytes]) -> None:
    if inputs:
        await sandbox.files.write_files(
            [
                WriteEntry(
                    path=f"{OUTPUT_DIR}/{name}",
                    data=data,
                    mode=600,
                    owner="root",
                    group="root",
                )
                for name, data in inputs.items()
            ]
        )
        # execd resolves named users. The bundled image runs scripts under a numeric
        # UID with no passwd entry, so apply it once to the freshly cleared directory.
        await _checked(sandbox, f"chown -R {SANDBOX_UID}:{SANDBOX_UID} {OUTPUT_DIR}")


def _new_names(directory: Path, names: tuple[str, ...], run_id: UUID) -> dict[str, str]:
    """Reserve distinct names within this batch. Final publication is still no-clobber."""
    used = set(names)
    changes = {}
    for name in names:
        if not valid_output_name(name):
            raise SkillSandboxError("Invalid sandbox output name.")
        if not os.path.lexists(directory / name):
            continue
        path = PurePosixPath(name)
        for index in range(1, 1026):
            suffix = "" if index == 1 else f"-{index}"
            new = f"{path.stem}-{run_id.hex[:12]}{suffix}{path.suffix}"
            if len(new.encode()) > 255:
                raise SkillSandboxError("Sandbox output name is too long.")
            if new not in used and not os.path.lexists(directory / new):
                used.add(new)
                changes[name] = new
                break
        else:
            raise SkillSandboxError("No available sandbox output name.")
    return changes


async def preserve_outputs(
    sandbox: Sandbox, directory: Path, outputs: dict[str, bytes], stdout: str, run_id: UUID
) -> str:
    """Rename the provider snapshot before recording the receipt so recovery agrees."""
    changes = await asyncio.to_thread(_new_names, directory, tuple(outputs), run_id)
    if not changes:
        return stdout
    await sandbox.files.move_files(
        [
            MoveEntry(source=f"{_EXPORT}/{old}", destination=f"{_EXPORT}/{new}")
            for old, new in changes.items()
        ]
    )
    for old, new in changes.items():
        outputs[new] = outputs.pop(old)

    # Document generators report their filename in JSON. Preserve arbitrary skill stdout.
    try:
        result = json.loads(stdout)
    except (ValueError, RecursionError):
        return stdout
    if (
        isinstance(result, dict)
        and isinstance(name := result.get("file"), str)
        and name in changes
        and result.get("path") == f"{OUTPUT_DIR}/{name}"
    ):
        result.update(file=changes[name], path=f"{OUTPUT_DIR}/{changes[name]}")
        return json.dumps(result, ensure_ascii=False)
    return stdout
