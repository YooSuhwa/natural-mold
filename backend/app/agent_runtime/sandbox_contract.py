from dataclasses import dataclass

OUTPUT_DIR = "/workspace/outputs"
MAX_OUTPUT_FILE_BYTES = 52_428_800


class SkillSandboxError(RuntimeError):
    """The sandbox could not run the command; the message is shown to the model."""


@dataclass(frozen=True, slots=True)
class SkillRunResult:
    stdout: str
    stderr: str
    returncode: int | None
    timed_out: bool = False
    sandbox_id: str | None = None


def valid_output_name(name: object) -> bool:
    return (
        isinstance(name, str)
        and name not in {"", ".", ".."}
        and not name.startswith(".")
        and not any(ord(c) < 32 or c in "/\\" for c in name)
    )
