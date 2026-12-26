"""Run one ``execute_in_skill`` command in its own OpenSandbox sandbox, then delete it.

docs/design-docs/skill-sandbox-docker.md. The sandbox gets a copy of the skill
directory and of the conversation's current output files, runs the command as an
unprivileged user with the per-command env (credentials never go into the
create-time env, which every later command could read), and the output files the
command wrote are copied back into ``output_dir``. Everything after that (path
rewrite, OUTPUT_FILES, redaction, artifact indexing) is the caller's, unchanged.

Network is denied. A skill that declares ``requires_network`` reaches only the
domains in ``execution_profile.network_domains`` plus the deployment allow-list
(``SKILL_SANDBOX_ALLOWED_DOMAINS``); internal ranges stay denied even then, which
keeps one sandbox away from another sandbox's unauthenticated execd (PoC
2026-11-02, §3.1). Feature plan v2 §15.3.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shlex
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from app.agent_runtime.evaluation_sandbox_policy import (
    EvaluationSandboxHooks as EvaluationSandboxHooks,
)
from app.agent_runtime.evaluation_sandbox_policy import (
    EvaluationWorkspace as EvaluationWorkspace,
)
from app.agent_runtime.evaluation_sandbox_policy import (
    evaluation_sandbox_available as evaluation_sandbox_available,
)
from app.agent_runtime.evaluation_sandbox_policy import (
    evaluation_sandbox_enabled as evaluation_sandbox_enabled,
)
from app.agent_runtime.evaluation_sandbox_policy import (
    evaluation_sandbox_reason as evaluation_sandbox_reason,
)
from app.agent_runtime.evaluation_sandbox_policy import (
    valid_evaluation_command as valid_evaluation_command,
)
from app.agent_runtime.sandbox_contract import (
    MAX_OUTPUT_FILE_BYTES,
    OUTPUT_DIR,
    SkillRunResult,
    SkillSandboxError,
)
from app.config import settings

if TYPE_CHECKING:
    from opensandbox import Sandbox
    from opensandbox.config import ConnectionConfig
    from opensandbox.models.sandboxes import NetworkPolicy

logger = logging.getLogger(__name__)

SKILL_DIR = "/workspace/skill"
_STARTED = "/workspace/.moldy-started"
SANDBOX_UID = 1000
MAX_OUTPUT_TOTAL_BYTES = 209_715_200
_LIFETIME_MARGIN_SECONDS = 120
_INTERNAL_RANGES = (
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "::1/128",
    "fc00::/7",
    "fe80::/10",
)
_DOMAIN = re.compile(r"^(\*\.)?([a-z0-9-]{1,63}\.)+[a-z]{2,63}$")
HOST_WORKSPACE_SKILLS = frozenset({"openwiki"})


CAPACITY_ERROR = "Sandbox capacity reached. Retry after an environment is released."


def at_capacity(exc: BaseException) -> bool:
    from opensandbox.exceptions import SandboxApiException

    return (
        isinstance(exc, SandboxApiException)
        and exc.status_code == 429
        and exc.error.code == "MOLDY_CAPACITY"
    )


def sandbox_argv(args: list[str]) -> list[str]:
    """``_prepare_skill_subprocess_args`` resolves host binaries; the image has its own."""
    if args[0] == sys.executable:
        return ["python", *args[1:]]
    if Path(args[0]).name != "curl":
        return ["node", *args[1:]]
    return args


def valid_domain(value: object) -> bool:
    """An FQDN or ``*.`` wildcard, lower case (the egress sidecar's target form)."""
    return isinstance(value, str) and _DOMAIN.fullmatch(value) is not None


def network_domains(profile: Mapping[str, Any] | None) -> tuple[str, ...]:
    """Domains the sandbox may reach: none unless the skill declares ``requires_network``."""
    profile = profile or {}
    if profile.get("requires_network") is not True:
        return ()
    declared = profile.get("network_domains")
    allowed = [*(declared if isinstance(declared, list) else [])]
    allowed += settings.skill_sandbox_allowed_domains.split(",")
    normalized = (d.strip().lower() for d in allowed if isinstance(d, str))
    return tuple(sorted({d for d in normalized if valid_domain(d)}))


def network_policy(domains: Sequence[str]) -> NetworkPolicy:
    from opensandbox.models.sandboxes import NetworkPolicy, NetworkRule

    if not domains:
        return NetworkPolicy(defaultAction="deny", egress=[])
    rules = [NetworkRule(action="deny", target=cidr) for cidr in _INTERNAL_RANGES]
    rules += [NetworkRule(action="allow", target=domain) for domain in domains]
    return NetworkPolicy(defaultAction="deny", egress=rules)


@contextmanager
def trace_span(run_id: str | None, metadata: dict[str, Any]) -> Iterator[Any]:
    """A ``sandbox`` span on the run's Langfuse trace; nothing when tracing is off."""
    from app.observability import langfuse
    from app.observability.langfuse_context import without_exception_details

    span_cm = None
    if run_id is not None and langfuse.is_langfuse_enabled():
        try:
            client = langfuse._get_langfuse_client()  # noqa: SLF001 - same package's client cache
            span_cm = client.start_as_current_observation(
                as_type="span",
                name="sandbox",
                trace_context={"trace_id": langfuse._trace_id_for_run(client, run_id)},  # noqa: SLF001
                metadata=metadata,
            )
        except Exception:
            logger.debug("sandbox trace span not started", exc_info=True)
    if span_cm is None:
        yield None
        return
    with without_exception_details(span_cm) as span:
        yield span


def read_skill_tree(root: Path, limit: int) -> list[tuple[str, bytes]]:
    from app.skills.package_hash import PackageHashError, manifest

    try:
        return list(manifest(root, limit))
    except (PackageHashError, OSError) as exc:
        raise SkillSandboxError("skill directory is invalid or too large for the sandbox.") from exc


def read_outputs(output_dir: Path) -> list[tuple[str, bytes]]:
    """The top-level output files a script may read (the host runner sees them too)."""
    if not output_dir.is_dir():
        return []
    files: list[tuple[str, bytes]] = []
    total = 0
    for path in sorted(output_dir.iterdir()):
        if path.is_symlink() or not path.is_file():
            continue
        total += path.stat().st_size
        if total > MAX_OUTPUT_TOTAL_BYTES:
            break
        files.append((path.name, path.read_bytes()))
    return files


def _safe_name(name: str) -> bool:
    return bool(name) and name not in {".", ".."} and "/" not in name and "\x00" not in name


def _write_output(output_dir: Path, name: str, content: bytes) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / name
    with tempfile.NamedTemporaryFile(dir=output_dir, delete_on_close=False) as stream:
        stream.write(content)
        stream.close()
        Path(stream.name).replace(target)


def _text(messages: list) -> str:
    """execd streams one message per line, without the newline."""
    return "".join(f"{message.text}\n" for message in messages)


async def run_in_sandbox(
    args: list[str],
    *,
    skill_dir: Path,
    output_dir: Path | None,
    env: dict[str, str],
    timeout_seconds: float,
    domains: Sequence[str],
) -> SkillRunResult:
    from opensandbox.exceptions import SandboxException

    from app.agent_runtime.personal_sandbox_document import (
        BUNDLED_DOCUMENT_HASHES,
        document_input,
        read_input,
    )
    from app.skills.package_hash import digest_package_files

    skill_files = await asyncio.to_thread(
        read_skill_tree, skill_dir, settings.skill_max_package_bytes
    )
    outputs = await asyncio.to_thread(read_outputs, output_dir) if output_dir is not None else None
    name = document_input(args)
    if (
        name
        and output_dir is not None
        and outputs is not None
        and not domains
        and not set(env) - {"PYTHONPATH", "HOME", "SKILL_OUTPUT_DIR", "OUTPUTS_DIR"}
        and await asyncio.to_thread(digest_package_files, sorted(skill_files))
        in BUNDLED_DOCUMENT_HASHES.values()
    ):
        content = await asyncio.to_thread(read_input, output_dir, name)
        if sum(len(data) for _, data in outputs) + len(content) > MAX_OUTPUT_TOTAL_BYTES:
            raise SkillSandboxError("Document input exceeds the sandbox transfer limit.")
        outputs.append((f".moldy-work/{name}", content))
    try:
        sandbox = await _create(timeout_seconds, domains)
    except SandboxException as exc:
        if at_capacity(exc):
            raise SkillSandboxError(CAPACITY_ERROR) from exc
        logger.warning("skill sandbox create failed: %s", type(exc).__name__)
        raise SkillSandboxError("skill sandbox is unavailable.") from exc
    try:
        await _upload(sandbox, skill_files, outputs)
        run = await run_command(sandbox, args, env, timeout_seconds)
        if run.returncode == 0 and not run.timed_out and output_dir is not None:
            await _download(sandbox, output_dir)
        return SkillRunResult(
            run.stdout, run.stderr, run.returncode, run.timed_out, sandbox_id=sandbox.id
        )
    except SandboxException as exc:
        logger.warning("skill sandbox run failed: %s", type(exc).__name__)
        raise SkillSandboxError("skill sandbox stopped before the command finished.") from exc
    finally:
        await asyncio.shield(_discard(sandbox))


def connection_config(timeout_seconds: float) -> ConnectionConfig:
    from opensandbox.config import ConnectionConfig

    return ConnectionConfig(
        api_key=settings.skill_sandbox_api_key or None,
        domain=settings.skill_sandbox_domain,
        use_server_proxy=settings.skill_sandbox_use_server_proxy,
        request_timeout=timedelta(seconds=timeout_seconds + 60),
    )


async def _create(timeout_seconds: float, domains: Sequence[str]) -> Sandbox:
    from opensandbox import Sandbox

    return await Sandbox.create(
        settings.skill_sandbox_image,
        connection_config=connection_config(timeout_seconds),
        network_policy=network_policy(domains),
        resource={"cpu": settings.skill_sandbox_cpu, "memory": settings.skill_sandbox_memory},
        metadata={"app": "moldy", "kind": "execute_in_skill"},
        timeout=timedelta(seconds=timeout_seconds + _LIFETIME_MARGIN_SECONDS),
        ready_timeout=timedelta(seconds=60),
    )


async def _upload(
    sandbox: Sandbox, skill_files: list[tuple[str, bytes]], outputs: list[tuple[str, bytes]] | None
) -> None:
    from opensandbox.models.filesystem import WriteEntry

    entries = [WriteEntry(path=f"{SKILL_DIR}/{rel}", data=data) for rel, data in skill_files]
    entries += [WriteEntry(path=f"{OUTPUT_DIR}/{name}", data=data) for name, data in outputs or ()]
    if entries:
        await sandbox.files.write_files(entries)
    ownership = f"chown -R {SANDBOX_UID}:{SANDBOX_UID} /workspace"
    if outputs is None:
        ownership = (
            f"chown 0:0 /workspace {OUTPUT_DIR} && chmod 0755 /workspace && "
            f"chmod 0555 {OUTPUT_DIR} && chown -R {SANDBOX_UID}:{SANDBOX_UID} {SKILL_DIR}"
        )
    prepared = await sandbox.commands.run(
        f"mkdir -p {SKILL_DIR} {OUTPUT_DIR} && touch {_STARTED} && {ownership}"
    )
    if prepared.exit_code != 0:
        raise SkillSandboxError("skill sandbox could not prepare the workspace.")


async def run_command(
    sandbox: Sandbox,
    args: list[str],
    env: dict[str, str],
    timeout_seconds: float,
    *,
    verified_stream: bool = False,
) -> SkillRunResult:
    from opensandbox.models.execd import RunCommandOpts

    opts = RunCommandOpts(
        working_directory=SKILL_DIR,
        timeout=timedelta(seconds=timeout_seconds),
        uid=SANDBOX_UID,
        gid=SANDBOX_UID,
        envs=env,
    )
    argv = sandbox_argv(args)
    if verified_stream:
        from app.agent_runtime.personal_sandbox_stream import run_verified

        return await run_verified(sandbox, argv, opts, timeout_seconds)
    started = asyncio.get_running_loop().time()
    execution = await sandbox.commands.run(shlex.join(argv), opts=opts)
    elapsed = asyncio.get_running_loop().time() - started
    code = execution.exit_code
    timed_out = (code is None or code < 0) and elapsed >= timeout_seconds
    stderr = _text(execution.logs.stderr)
    if execution.error is not None and code is None and not timed_out:
        stderr += f"\n[{execution.error.name}] {execution.error.value}"
    return SkillRunResult(
        stdout=_text(execution.logs.stdout),
        stderr=stderr,
        returncode=None if timed_out else code,
        timed_out=timed_out,
    )


async def _download(sandbox: Sandbox, output_dir: Path) -> None:
    listing = await sandbox.commands.run(
        f"find {OUTPUT_DIR} -maxdepth 1 -type f -newer {_STARTED} -printf '%f\\t%s\\n'"
    )
    total = 0
    for line in _text(listing.logs.stdout).splitlines():
        name, _, size = line.rpartition("\t")
        if not _safe_name(name) or not size.isdigit():
            continue
        total += int(size)
        if int(size) > MAX_OUTPUT_FILE_BYTES or total > MAX_OUTPUT_TOTAL_BYTES:
            logger.warning("skill sandbox output over the size limit was not copied")
            continue
        content = await sandbox.files.read_bytes(f"{OUTPUT_DIR}/{name}")
        await asyncio.to_thread(_write_output, output_dir, name, content)


async def _discard(sandbox: Sandbox) -> None:
    try:
        await sandbox.kill()
    except Exception:
        logger.warning("skill sandbox delete failed: %s", sandbox.id, exc_info=True)
    try:
        await sandbox.close()
    except Exception:
        logger.debug("skill sandbox close failed", exc_info=True)


def evaluation_metadata(run_id: UUID, trial_id: UUID, resource_key: UUID) -> dict[str, str]:
    return {
        "app": "moldy",
        "kind": "skill_evaluation_agent",
        "run_id": str(run_id),
        "trial_id": str(trial_id),
        "resource_key": str(resource_key),
    }


def _evaluation_connection(timeout_seconds: float) -> ConnectionConfig:
    from opensandbox.transport import RetryPolicy

    if not settings.skill_sandbox_domain or not settings.skill_sandbox_api_key:
        raise SkillSandboxError("sandbox_unavailable")
    cfg = connection_config(timeout_seconds)
    cfg.retry_policy = RetryPolicy.disabled()
    cfg.disable_metrics = True
    return cfg


async def create_evaluation_sandbox(
    workspace: EvaluationWorkspace, resource_key: UUID, timeout_seconds: float
) -> Sandbox:
    from opensandbox import Sandbox

    if not evaluation_sandbox_enabled():
        raise SkillSandboxError("sandbox_unavailable")
    return await Sandbox.create(
        settings.skill_sandbox_image,
        connection_config=_evaluation_connection(timeout_seconds),
        network_policy=network_policy(()),
        resource={"cpu": settings.skill_sandbox_cpu, "memory": settings.skill_sandbox_memory},
        metadata=evaluation_metadata(workspace.run_id, workspace.trial_id, resource_key),
        timeout=timedelta(seconds=timeout_seconds + _LIFETIME_MARGIN_SECONDS),
        ready_timeout=timedelta(seconds=60),
    )


async def check_evaluation_sandbox(
    sandbox: Sandbox, workspace: EvaluationWorkspace, resource_key: UUID
) -> None:
    info = await sandbox.get_info()
    metadata = evaluation_metadata(workspace.run_id, workspace.trial_id, resource_key)
    policy = await sandbox.get_egress_policy()
    if (
        info.id != sandbox.id
        or info.image is None
        or info.image.image != settings.skill_sandbox_image
        or any((info.metadata or {}).get(k) != v for k, v in metadata.items())
        or policy is None
        or not {"default_action", "egress"} <= policy.model_fields_set
        or policy.default_action != "deny"
        or policy.egress != []
        or not evaluation_sandbox_enabled()
    ):
        raise SkillSandboxError("sandbox_unavailable")


async def cleanup_evaluation_sandbox(
    run_id: UUID,
    trial_id: UUID,
    resource_key: UUID,
    sandbox_id: str | None,
    *,
    require_match: bool = False,
) -> bool:
    from opensandbox import SandboxManager
    from opensandbox.exceptions import SandboxException

    from app.agent_runtime.evaluation_sandbox_policy import private_sandbox_diagnostics
    from app.agent_runtime.sandbox_lifecycle import WorkspaceIdentityError, delete_owned_sandbox

    metadata = evaluation_metadata(run_id, trial_id, resource_key)
    try:
        with private_sandbox_diagnostics():
            async with (
                asyncio.timeout(30),
                await SandboxManager.create(_evaluation_connection(15)) as manager,
            ):
                return await delete_owned_sandbox(
                    manager, metadata, sandbox_id, require_match=require_match, wait=True
                )
    except (SandboxException, WorkspaceIdentityError, SkillSandboxError, OSError, ValueError):
        return False
