"""Transfer just the requested input for a bundled document generator."""

import os
import stat
from pathlib import Path, PurePosixPath
from typing import Final

from app.agent_runtime.goal_sandbox_provider import valid_output_name
from app.agent_runtime.skill_sandbox import MAX_OUTPUT_FILE_BYTES, OUTPUT_DIR, SkillSandboxError

# Only used for the per-call private input compatibility path. Not a reuse policy.
BUNDLED_DOCUMENT_HASHES: Final = {
    "docx-document": "087800f5f12af3ffa443235ab08791273d460f5bd4ecde117c102ec8442abefe",
    "pptx-presentation": "19e761df7bff2dac89668166761ab11376d44b0faa004fd221a06f83c47f37ba",
    "xlsx-spreadsheet": "ec1891b05b8f77662dd2e895c5b83d762ed099e7edf79ecec4ddc5bcc46cc42c",
}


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
    if not name.endswith(".json"):
        raise SkillSandboxError("Invalid skill input.")
    return read_private_input(directory, name)


def read_private_input(directory: Path, name: str) -> bytes:
    """Never follow conversation-controlled links or read from a device or pipe."""
    if not valid_output_name(name):
        raise SkillSandboxError("Invalid skill input.")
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
        raise SkillSandboxError("Skill input unavailable.") from exc
    raise SkillSandboxError("Invalid skill input.")
