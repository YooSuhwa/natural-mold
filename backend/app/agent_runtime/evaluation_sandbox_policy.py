from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Protocol
from uuid import UUID

import httpx

from app import sandbox_controls
from app.config import settings
from app.outbound.client import outbound_http_client

_ENGINES = {".py": "python", ".js": "node", ".mjs": "node", ".cjs": "node"}
_DISALLOWED = re.compile(r"[\x00-\x1f;&|<>$\x60\\]|://")


_sandbox_scope = ContextVar("evaluation_sandbox_diagnostics", default=False)


def _ordinary_request(record: logging.LogRecord) -> bool:
    return not _sandbox_scope.get()


@contextmanager
def private_sandbox_diagnostics() -> Iterator[None]:
    for name in (
        "opensandbox.sandbox",
        "opensandbox.manager",
        "opensandbox.adapters.sandboxes_adapter",
        "opensandbox.adapters.command_adapter",
        "opensandbox.adapters.filesystem_adapter",
        "opensandbox.adapters.egress_adapter",
        "opensandbox.adapters.health_adapter",
        "opensandbox.adapters.converter.command_execution",
        "opensandbox.adapters.converter.exception_converter",
        "opensandbox.adapters.converter.response_handler",
        "httpx",
    ):
        logging.getLogger(name).addFilter(_ordinary_request)
    token = _sandbox_scope.set(True)
    try:
        yield
    finally:
        _sandbox_scope.reset(token)


@dataclass(frozen=True, slots=True)
class EvaluationSandboxHooks:
    reserve: Callable[[UUID], Awaitable[bool]]
    bind: Callable[[UUID, str], Awaitable[bool]]
    release: Callable[[UUID], Awaitable[bool]]
    authorize: Callable[[list[str]], Awaitable[None]]


class EvaluationWorkspace(Protocol):
    @property
    def slug(self) -> str: ...

    @property
    def run_id(self) -> UUID: ...

    @property
    def trial_id(self) -> UUID: ...

    @property
    def has_skill(self) -> bool: ...

    @property
    def scripts(self) -> tuple[str, ...]: ...

    @property
    def skill(self) -> dict[str, bytes]: ...

    @property
    def inputs(self) -> dict[str, bytes]: ...

    @property
    def outputs(self) -> dict[str, bytes]: ...

    def verify(self) -> None: ...
    def replace_outputs(self, outputs: dict[str, bytes]) -> None: ...


def _engine(script: str) -> str | None:
    from app.skills.package_hash import PackageHashError, canonical_path

    if not isinstance(script, str):
        return None
    try:
        if canonical_path(script) != script or not script.startswith("scripts/"):
            return None
    except PackageHashError:
        return None
    path = PurePosixPath(script)
    if any(part.startswith(".") for part in path.parts) or _DISALLOWED.search(script):
        return None
    return _ENGINES.get(path.suffix.lower())


def valid_evaluation_command(argv: list[str], scripts: tuple[str, ...]) -> bool:
    if (
        not isinstance(argv, list)
        or len(argv) < 2
        or any(not isinstance(arg, str) or _DISALLOWED.search(arg) for arg in argv)
        or argv[1] not in scripts
        or _engine(argv[1]) != argv[0]
    ):
        return False
    try:
        if len(" ".join(argv).encode()) > 8192:
            return False
    except UnicodeError:
        return False
    for arg in argv[2:]:
        value = arg.partition("=")[2] if arg.startswith("-") and "=" in arg else arg
        if ".." in value.split("/"):
            return False
        if value.startswith("/") and not re.match(
            r"/workspace/(inputs|outputs|skill)(?:/|$)", value
        ):
            return False
    return True


def evaluation_sandbox_enabled() -> bool:
    policy = sandbox_controls.override()
    return bool(
        (settings.skill_sandbox_enabled or settings.planned_sandbox_enabled)
        and (policy is None or policy.enabled)
        and settings.skill_sandbox_key_configured
        and settings.skill_sandbox_domain
        and re.fullmatch(r"sha256:[0-9a-f]{64}", settings.skill_sandbox_image)
    )


async def evaluation_sandbox_reason(scripts: tuple[str, ...]) -> str | None:
    if not scripts:
        return "no_script"
    engines = {_engine(script) for script in scripts}
    if None in engines:
        return "unsupported_skill"
    return await _engine_readiness({engine for engine in engines if engine})


async def _engine_readiness(engines: set[str]) -> str | None:
    if not evaluation_sandbox_enabled():
        return "sandbox_unavailable"
    host = settings.skill_sandbox_domain.rstrip("/").removesuffix("/v1")
    if not host.startswith(("http://", "https://")):
        host = f"http://{host}"
    try:
        url = httpx.URL(host)
        if url.userinfo or url.query or url.fragment or not url.host:
            return "sandbox_unavailable"
        with private_sandbox_diagnostics():
            async with outbound_http_client(timeout=5, environment_proxies=False) as client:
                response = await client.get(f"{host}/health")
                response.raise_for_status()
                status = response.json()
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError):
        return "sandbox_unavailable"
    profile = status.get("evaluation") if isinstance(status, dict) else None
    if (
        not isinstance(profile, dict)
        or status.get("status") != "healthy"
        or profile.get("image_fingerprint")
        != hashlib.sha256(settings.skill_sandbox_image.encode()).hexdigest()
    ):
        return "sandbox_unavailable"
    available = profile.get("engines")
    if not isinstance(available, list) or any(
        name not in available for name in engines | {"python"}
    ):
        return "unsupported_skill"
    return None


async def evaluation_sandbox_available(scripts: tuple[str, ...] | None = None) -> bool:
    if scripts is None:
        return await _engine_readiness({"python"}) is None
    return await evaluation_sandbox_reason(scripts) is None
