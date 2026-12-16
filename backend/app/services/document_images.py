"""Read-only Docker checks for local document workers."""

import re
import shutil
import subprocess


def local_image_available(reference: str) -> bool:
    docker = shutil.which("docker")
    if not docker or not reference or reference.startswith("-"):
        return False
    try:
        result = subprocess.run(  # noqa: S603
            [docker, "image", "inspect", "--format", "{{.Id}}", "--", reference],
            capture_output=True,
            check=False,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    identity = result.stdout.strip()
    return (
        result.returncode == 0
        and re.fullmatch(rb"sha256:[0-9a-f]{64}", identity) is not None
        and (not reference.startswith("sha256:") or identity == reference.encode())
    )
