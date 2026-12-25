"""Trusted Docker executable resolution for independent cleanup validators."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Final, Never

SYSTEM_PATH_CANDIDATES: Final = (
    "/usr/local/bin",
    "/usr/bin",
    "/bin",
    "/usr/sbin",
    "/sbin",
)
MANDATORY_SYSTEM_PATHS: Final = frozenset({"/usr/bin", "/bin"})


class DockerTrustError(OSError):
    """Stable failure for an unavailable or untrusted Docker executable."""


def _reject(error: OSError | None = None) -> Never:
    rejection = DockerTrustError("docker_preflight_failed")
    if error is None:
        raise rejection
    raise rejection from error


def _trusted_system_paths() -> tuple[str, ...]:
    paths: list[str] = []
    for raw_path in SYSTEM_PATH_CANDIDATES:
        path = Path(raw_path)
        try:
            metadata = path.stat()
        except FileNotFoundError:
            continue
        except OSError as error:
            _reject(error)
        is_unsafe_directory = (
            not stat.S_ISDIR(metadata.st_mode)
            or metadata.st_uid != 0
            or metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        )
        if is_unsafe_directory:
            if raw_path in MANDATORY_SYSTEM_PATHS:
                _reject()
            continue
        paths.append(raw_path)
    if not MANDATORY_SYSTEM_PATHS.issubset(paths):
        _reject()
    return tuple(paths)


def _require_target_outside_omitted_system_paths(
    target: Path, system_paths: tuple[str, ...]
) -> None:
    omitted_roots = tuple(
        Path(raw_path) for raw_path in SYSTEM_PATH_CANDIDATES if raw_path not in system_paths
    )
    if any(target.is_relative_to(root) for root in omitted_roots):
        _reject()


def _trusted_target(path: Path) -> Path:
    """Return the real file behind Docker when only its owner or root can change it."""
    try:
        target = path.resolve(strict=True)
        metadata = target.stat()
    except OSError as error:
        _reject(error)
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid not in {0, os.getuid()}
        or metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        or not os.access(target, os.X_OK)
    ):
        _reject()
    return target


def docker_subprocess_environment(
    inherited: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build an endpoint-neutral Docker environment with one explicit bootstrap secret."""
    environment = {
        "HOME": "/",
        "LC_ALL": "C",
        "PATH": os.pathsep.join(_trusted_system_paths()),
    }
    if inherited is not None and "POSTGRES_PASSWORD" in inherited:
        environment["POSTGRES_PASSWORD"] = inherited["POSTGRES_PASSWORD"]
    return environment


def resolve_trusted_docker() -> str:
    """Return Docker from fixed reviewed prefixes, never inherited PATH."""
    system_paths = _trusted_system_paths()
    selected = shutil.which("docker", path=os.pathsep.join(system_paths))
    if selected is None:
        _reject()
    _require_target_outside_omitted_system_paths(_trusted_target(Path(selected)), system_paths)
    return selected


def probe_docker(arguments: tuple[str, ...], *, timeout: float) -> subprocess.CompletedProcess[str]:
    """Run one read-only Docker probe without caller-selected daemon state."""
    docker = resolve_trusted_docker()
    environment = docker_subprocess_environment()
    command = (docker, *arguments)
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env=environment,
    )
