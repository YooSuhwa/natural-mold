"""Transfer just the requested input for a bundled document generator."""

import asyncio
import json
import os
import stat
from pathlib import Path, PurePosixPath
from uuid import UUID

from opensandbox import Sandbox
from opensandbox.models.filesystem import MoveEntry

from app.agent_runtime.goal_sandbox_provider import _EXPORT, valid_output_name
from app.agent_runtime.skill_sandbox import MAX_OUTPUT_FILE_BYTES, OUTPUT_DIR, SkillSandboxError

_WORK = ".moldy-work"


def document_input(args: list[str]) -> str | None:
    """None means use the ordinary sandbox, an empty name means a packaged example."""
    if (
        len(args) != 6
        or Path(args[0]).name != "node"
        or args[1]
        not in {"scripts/create_docx.cjs", "scripts/create_pptx.cjs", "scripts/create_xlsx.cjs"}
        or {args[2], args[4]} != {"--input", "--output"}
    ):
        return None
    source = PurePosixPath(args[args.index("--input") + 1])
    if source.parent == PurePosixPath("examples") and source.suffix == ".json":
        return ""
    if (
        source.parent == PurePosixPath(OUTPUT_DIR, _WORK)
        and source.suffix == ".json"
        and valid_output_name(source.name)
    ):
        return source.name
    return None


def read_input(directory: Path, name: str) -> bytes:
    """Never follow a conversation-controlled link or open a device or pipe for reading."""
    if not valid_output_name(name) or not name.endswith(".json"):
        raise SkillSandboxError("Invalid document input.")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    try:
        root = os.open(directory, flags)
        try:
            work = os.open(_WORK, flags, dir_fd=root)
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=work)
            finally:
                os.close(work)
        finally:
            os.close(root)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if (
                stat.S_ISREG(info.st_mode)
                and info.st_nlink == 1
                and info.st_size <= MAX_OUTPUT_FILE_BYTES
            ):
                data = stream.read(info.st_size + 1)
                if len(data) == info.st_size:
                    return data
    except OSError as exc:
        raise SkillSandboxError("Document input unavailable.") from exc
    raise SkillSandboxError("Invalid document input.")


async def stage_input(sandbox: Sandbox, name: str, content: bytes) -> None:
    # prepare_workspace has emptied OUTPUT_DIR. The snapshot only publishes top-level files.
    await sandbox.files.write_file(
        f"{OUTPUT_DIR}/{_WORK}/{name}", content, mode=444, owner="root", group="root"
    )


async def preserve_document(
    sandbox: Sandbox, directory: Path, outputs: dict[str, bytes], stdout: str, run_id: UUID
) -> str:
    """Keep the approved command intact and rename its snapshot before recording the receipt."""
    if len(outputs) != 1:
        return stdout
    name = next(iter(outputs))
    if not valid_output_name(name):
        raise SkillSandboxError("Invalid document output name.")
    if not await asyncio.to_thread(os.path.lexists, directory / name):
        return stdout
    path = PurePosixPath(name)
    new = f"{path.stem}-{run_id.hex[:12]}{path.suffix}"
    if len(new.encode()) > 255:
        raise SkillSandboxError("Document output name is invalid or too long.")
    await sandbox.files.move_files(
        [MoveEntry(source=f"{_EXPORT}/{name}", destination=f"{_EXPORT}/{new}")]
    )
    outputs[new] = outputs.pop(name)
    return json.dumps({"ok": True, "file": new, "path": f"{OUTPUT_DIR}/{new}"}, ensure_ascii=False)
