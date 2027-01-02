from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import quote

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import PrivateAttr
from sqlalchemy.ext.asyncio import AsyncSession

from app import sandbox_controls
from app.agent_runtime import skill_sandbox
from app.agent_runtime.goal_sandbox_scope import goal_sandbox_runner_for
from app.agent_runtime.skill_builder.eval_cancellation import EvalRunCancelled
from app.agent_runtime.skill_execution_policy import (
    _expand_shell_vars,
    _prepare_skill_subprocess_args,
    _requires_network,
    _resolve_skill_node_modules,
    _skill_timeout_seconds,
    sandbox_denial_for_prepare_error,
    skill_timeout_policy_error,
)
from app.agent_runtime.skill_executor_audit import (
    record_credential_audits,
    record_sandbox_denial,
    record_sandbox_run,
)
from app.agent_runtime.skill_sandbox import SkillRunResult, SkillSandboxError
from app.agent_runtime.ui_data_projection import PICTURE_NOTE
from app.config import settings
from app.exceptions import AppError
from app.marketplace.diagram_export import export_png
from app.marketplace.document_skills import DOCUMENT_STUDIOS
from app.marketplace.skill_runtime import (
    ResolvedCredential,
    SkillRuntimeDescriptor,
    SkillToolContext,
)
from app.tools.keys import ASKS_FIRST, attach_parts, skill_ref
from app.tools.risk import attach_tool_risk, execute_in_skill_risk

__all__ = [
    "_create_skill_execute_tool",
    "execute_evaluation_command",
    "_expand_shell_vars",
    "_prepare_skill_subprocess_args",
    "_skill_timeout_seconds",
]


_DOCUMENT_HELPERS = {"diagram-design", "chester-korean-style", "humanize-korean"}
_PICTURES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}


def picture_note(thread_id: str, names: Iterable[str]) -> str:
    """What an answer has to write to show the pictures among ``names``."""
    links = [
        f"![image](/api/conversations/{thread_id}/files/"
        + re.sub(r"[\s()<>%#?\\]", lambda found: quote(found[0]), name)
        + ")"
        for name in names
        if Path(name).suffix.lower() in _PICTURES
    ]
    return f"{PICTURE_NOTE}{' '.join(links)}\n\n" if links else ""


def _output_signatures(root: Path) -> dict[str, tuple[int, int, int]]:
    snapshot = {}
    for entry in root.iterdir():
        try:
            if entry.is_symlink() or not entry.is_file():
                continue
            info = entry.stat()
        except FileNotFoundError:
            continue
        snapshot[entry.name] = info.st_ino, info.st_size, info.st_mtime_ns
    return snapshot


async def _run_on_host(
    args: list[str], *, cwd: Path, env: dict[str, str], timeout_seconds: float
) -> SkillRunResult:
    proc = await asyncio.create_subprocess_exec(
        *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return SkillRunResult(stdout="", stderr="", returncode=None, timed_out=True)
    except asyncio.CancelledError:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        raise
    return SkillRunResult(
        stdout=stdout.decode("utf-8", errors="replace"),
        stderr=stderr.decode("utf-8", errors="replace"),
        returncode=proc.returncode,
    )


async def _run_sandboxed(
    ctx: SkillToolContext,
    descriptor: SkillRuntimeDescriptor,
    args: list[str],
    *,
    skill_dir: Path,
    output_dir: Path | None,
    env: dict[str, str],
    timeout_seconds: float,
) -> SkillRunResult:
    """The sandbox run plus its audit event and trace span (plan v2 §15.3)."""
    domains = skill_sandbox.network_domains(descriptor.execution_profile)
    details: dict[str, object] = {
        "command_executable": Path(args[0]).name,
        "network_domains": list(domains),
        "timeout_seconds": timeout_seconds,
    }
    started = time.monotonic()

    async def audit(outcome: str, reason: str | None, **extra: object) -> None:
        extra["duration_ms"] = int((time.monotonic() - started) * 1000)
        await record_sandbox_run(
            ctx, descriptor, outcome=outcome, reason_code=reason, details={**details, **extra}
        )

    from app.observability.otlp import set_values

    with skill_sandbox.trace_span(ctx.run_id, {"skill_slug": descriptor.slug, **details}) as span:
        try:
            policy = sandbox_controls.override()
            if policy is not None and not policy.enabled:
                raise SkillSandboxError("Sandbox execution disabled by administrator.")
            run = None
            goal_runner = goal_sandbox_runner_for(ctx.goal_sandbox_run_id)
            if (
                output_dir is not None
                and settings.goal_sandbox_enabled
                and goal_runner is not None
                and not domains
            ):
                run = await goal_runner(
                    ctx,
                    descriptor,
                    args,
                    skill_dir=skill_dir,
                    env=env,
                    timeout_seconds=timeout_seconds,
                )
            if run is None:
                run = await skill_sandbox.run_in_sandbox(
                    args,
                    skill_dir=skill_dir,
                    output_dir=output_dir,
                    env=env,
                    timeout_seconds=timeout_seconds,
                    domains=domains,
                )
        except SkillSandboxError as exc:
            await audit("failure", "sandbox_unavailable", error=str(exc))
            raise
        except asyncio.CancelledError:
            await asyncio.shield(audit("failure", "cancelled"))
            raise
        result = {"sandbox_id": run.sandbox_id, "exit_code": run.returncode}
        set_values(span, **result, timed_out=run.timed_out)
    if run.timed_out:
        await audit("failure", "timeout", **result)
    elif run.returncode != 0:
        await audit("failure", "nonzero_exit", **result)
    else:
        await audit("success", None, **result)
    return run


def _evaluation_allowed(
    ctx: SkillToolContext,
    descriptor: SkillRuntimeDescriptor,
    workspace: skill_sandbox.EvaluationWorkspace,
    argv: list[str],
) -> bool:
    from app.agent_runtime.runtime_policy import ToolApprovalToolV1
    from app.approvals.tool_modes import Decision

    profile = descriptor.execution_profile or {}
    if (
        ctx.audit_kind != "skill_evaluation.agent"
        or ctx.user_id is None
        or ctx.run_id != str(workspace.run_id)
        or not workspace.has_skill
        or descriptor.slug != workspace.slug
        or ctx.descriptors.get(workspace.slug) is not descriptor
        or descriptor.credential_bindings
        or descriptor.asks_first
        or descriptor.slug in skill_sandbox.HOST_WORKSPACE_SKILLS
        or descriptor.slug in DOCUMENT_STUDIOS
        or descriptor.slug in {"verified-document", "image-generation"}
        or profile.get("requires_workspace")
        or profile.get("requires_network")
        or profile.get("network_domains")
        or profile.get("tool_dependencies")
        or (descriptor.inspection or {}).get("network")
        or skill_timeout_policy_error(descriptor)
        or not skill_sandbox.valid_evaluation_command(argv, workspace.scripts)
    ):
        return False
    if not descriptor.approval_default:
        return True
    try:
        approval = ToolApprovalToolV1.model_validate(descriptor.approval_default)
    except ValueError:
        return False
    if approval.mode != "when":
        return approval.mode == "never"
    args = {
        "command": shlex.join(argv),
        "argv": argv,
        "skill_directory": f"/skills/{workspace.slug}",
    }
    return Decision("when", "tool_default", approval.rule).for_arguments(args) == "auto"


async def execute_evaluation_command(
    ctx: SkillToolContext,
    workspace: skill_sandbox.EvaluationWorkspace,
    hooks: skill_sandbox.EvaluationSandboxHooks,
    argv: list[str],
    *,
    audit_db: AsyncSession | None = None,
) -> dict[str, Any]:
    from app.agent_runtime.evaluation_sandbox import run_evaluation_sandbox
    from app.agent_runtime.evaluation_sandbox_policy import private_sandbox_diagnostics

    descriptor = ctx.descriptors.get(workspace.slug)
    outcome, reason = "denied", "policy_denied"
    details: dict[str, object] = {"trial_id": str(workspace.trial_id)}

    def observe(record: dict[str, Any]) -> None:
        details.update(sandbox_id=record["sandbox_id"], exit_code=record["returncode"])
        if ctx.evaluation_observer is not None:
            ctx.evaluation_observer({**record, "argv": list(record["argv"])})

    try:
        if descriptor is None or not _evaluation_allowed(ctx, descriptor, workspace, argv):
            denial = {
                "skill": workspace.slug,
                "argv": list(argv) if isinstance(argv, list) else [],
                "state": "denied",
                "started": False,
                "returncode": None,
                "started_at": None,
                "completed_at": None,
                "sandbox_id": None,
                "stdout": "",
                "stderr": "",
            }
            observe(denial)
            return denial
        timeout = _skill_timeout_seconds(descriptor)
        command = list(argv)

        async def authorize(args: list[str]) -> None:
            if ctx.recheck is not None:
                await ctx.recheck()
            authorization = await hooks.authorize(args)
            if (
                authorization is not None
                or command != args
                or not _evaluation_allowed(ctx, descriptor, workspace, command)
                or _skill_timeout_seconds(descriptor) != timeout
            ):
                raise AppError("evaluation_changed", "실행 조건이 변경됐어요.", 409)

        outcome, reason = "failure", "sandbox_error"
        with private_sandbox_diagnostics():
            result = await run_evaluation_sandbox(
                workspace, replace(hooks, authorize=authorize), command, timeout, observe
            )
        if result["state"] == "timed_out":
            reason = "timeout"
        elif result["returncode"] != 0:
            reason = "nonzero_exit"
        else:
            outcome, reason = "success", None
        return result
    except (asyncio.CancelledError, EvalRunCancelled):
        outcome, reason = "failure", "cancelled"
        raise
    except AppError:
        outcome, reason = "denied", "policy_denied"
        raise
    finally:
        if descriptor is not None and ctx.audit_kind == "skill_evaluation.agent":
            await record_sandbox_run(
                ctx,
                descriptor,
                outcome=outcome,
                reason_code=reason,
                details=details,
                audit_db=audit_db,
            )


class RootGoalSkillTool(StructuredTool):
    """The ordinary skill tool with a root-only authorization for retained workspaces."""

    _child_coroutine: Callable[[str, str], Awaitable[str]] = PrivateAttr()
    _plan_context: SkillToolContext = PrivateAttr()

    def for_subagent(self) -> StructuredTool:
        return self.model_copy(update={"coroutine": self._child_coroutine})


def _create_skill_execute_tool(ctx: SkillToolContext) -> BaseTool:
    """스킬 디렉토리에서 Python 스크립트를 실행하는 도구를 생성.

    ADR-017 Slice E refactor — the tool now closes over a
    ``SkillToolContext`` (output_dir + thread_id + runtime_root + slug
    descriptor map). Stage 1 preserves the legacy validation surface;
    stage 2 swaps ``runtime_root`` to the per-thread location and adds
    "unknown slug" rejection. The closure shape was deliberately
    chosen to avoid an argument explosion on the inner ``execute_in_skill``
    body — see Bezos OI-3.
    """

    output_dir = None if ctx.requires_sandbox else ctx.output_dir
    api_file_prefix = (
        f"/api/conversations/{ctx.thread_id}/files/"
        if ctx.thread_id and output_dir is not None
        else ""
    )
    _path_re = re.compile(re.escape(str(output_dir)) + r"/([^\s\n]+)") if api_file_prefix else None

    async def dispatch(ctx: SkillToolContext, skill_directory: str, command: str) -> str:
        """스킬 디렉토리에서 Python 스크립트를 실행합니다.

        Args:
            skill_directory: 스킬 디렉토리의 가상 경로
                (예: /runtime/<thread_id>/skills/<slug>/).
            command: 실행할 명령어 (예: python scripts/mark_seat.py search 회의실)
        """
        from app.chat_recovery.fence import current_run_fence
        from app.skills.execution import skill_dispatch

        fence = current_run_fence()
        if fence and fence.skill_policy_mode == "enforce" and ctx.audit_kind == "execute_in_skill":
            if not ctx.goal_sandbox_run_id or not skill_dispatch.active():
                return "Error: 이 작업의 실행 승인을 확인할 수 없어요."
            return await skill_dispatch.execute(ctx, skill_directory, command)
        requested_slug = Path(skill_directory.strip("/")).name
        descriptor = ctx.descriptors.get(requested_slug)
        if descriptor is None:
            return f"Error: skill not attached to this agent: {requested_slug}"

        if "image_endpoint" in descriptor.credential_bindings or (
            descriptor.slug == "image-generation"
            and any(
                c.decrypted.get("base_url") or "IMAGE_API_KEY" in c.env_map.values()
                for c in descriptor.credential_bindings.values()
            )
        ):
            return "Error: 사진 전송과 비용을 승인할 수 있는 대화에서 시도해 주세요."

        if ctx.audit_kind in {"skill_evaluation", "skill_evaluation.agent"}:
            return "Error: test_approval_required"
        if ctx.recheck:
            await ctx.recheck()
        resolved = descriptor.runtime_storage_path.resolve()
        if not resolved.is_relative_to(ctx.runtime_root.resolve()) or not resolved.is_dir():
            return f"Error: invalid skill directory: {skill_directory}"

        sandboxed = settings.skill_sandbox_enabled
        if settings.app_env == "production" and not sandboxed:
            return "Error: skill sandbox is required in production."
        isolation_required = (
            descriptor.inspection is not None
            or ctx.recheck is not None
            or ctx.audit_kind == "skill_builder.draft_test"
            or (descriptor.execution_profile or {}).get("requires_sandbox", False) is not False
        )
        if ctx.requires_sandbox and not sandboxed:
            return "Error: a room skill requires an isolated skill sandbox."
        if sandboxed and descriptor.slug in skill_sandbox.HOST_WORKSPACE_SKILLS:
            await record_sandbox_denial(
                ctx, descriptor, reason_code="sandbox_unsupported", executable="unknown"
            )
            return (
                "Error: this skill keeps a workspace outside the conversation, which the "
                "skill sandbox does not support yet."
            )
        out = skill_sandbox.OUTPUT_DIR if sandboxed else str(output_dir)
        skill_home = skill_sandbox.SKILL_DIR if sandboxed else str(resolved)
        env = {
            "PYTHONPATH": skill_home,
            "HOME": skill_home,
            "SKILL_OUTPUT_DIR": out,
            "OUTPUTS_DIR": out,
        }
        if descriptor.slug == "markdown-document" and ctx.goal_sandbox_run_id and not sandboxed:
            env["MOLDY_DOCUMENT_RUN"] = ctx.goal_sandbox_run_id
        if not sandboxed:
            env["PATH"] = os.environ.get("PATH", "/usr/bin:/usr/local/bin")
            node_modules = _resolve_skill_node_modules()
            if node_modules is not None:
                env["NODE_PATH"] = str(node_modules)
            for key in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
                value = os.environ.get(key)
                if value:
                    env[key] = value
        injected_env: dict[str, str] = {}
        injected_credentials: list[tuple[str, ResolvedCredential]] = []
        for requirement_key, rc in descriptor.credential_bindings.items():
            injected = False
            for field, env_name in rc.env_map.items():
                value = rc.decrypted.get(field)
                if value is None:
                    continue
                env[env_name] = value
                injected_env[env_name] = value
                injected = True
            if injected:
                injected_credentials.append((requirement_key, rc))

        document_helper = descriptor.slug in _DOCUMENT_HELPERS
        if document_helper and command.startswith("python3 "):
            command = "python " + command.removeprefix("python3 ")
        args, error = _prepare_skill_subprocess_args(command, resolved=resolved, env=env)
        if (
            args
            and descriptor.slug == "diagram-design"
            and any(part in {"&&", "||", ";", "|"} for part in args)
        ):
            return "Error: 도식 스크립트는 한 번에 하나씩 실행하세요."
        if error is not None or args is None:
            denial = sandbox_denial_for_prepare_error(command, error or "")
            if denial is not None:
                reason_code, denied_executable = denial
                await record_sandbox_denial(
                    ctx,
                    descriptor,
                    reason_code=reason_code,
                    executable=denied_executable,
                )
            return error or "Error: invalid command."
        studio = descriptor.slug in DOCUMENT_STUDIOS
        studio_draft = (
            studio
            and len(args) == 4
            and args[1:3] == ["scripts/prepare.py", "--input"]
            and args[3].removeprefix(f"/conversations/{ctx.thread_id}/").startswith("draft-")
        )
        if isolation_required and not sandboxed and not studio_draft:
            return "Error: this skill requires an isolated skill sandbox."
        timeout_error = skill_timeout_policy_error(descriptor)
        if timeout_error is not None:
            await record_sandbox_denial(
                ctx,
                descriptor,
                reason_code="timeout_policy",
                executable=Path(args[0]).name,
            )
            return timeout_error
        timeout_seconds = _skill_timeout_seconds(descriptor)
        executable = Path(args[0]).name
        if executable == "curl" and not _requires_network(descriptor):
            await record_sandbox_denial(
                ctx,
                descriptor,
                reason_code="undeclared_network",
                executable=executable,
            )
            return "Error: network access requires execution_profile.requires_network=true."
        await record_credential_audits(
            ctx,
            descriptor,
            injected_credentials=injected_credentials,
            executable=executable,
            timeout_seconds=timeout_seconds,
        )

        verified = studio or descriptor.slug == "verified-document"
        publisher = ctx.studio_publishers.get(descriptor.slug) if studio else ctx.document_publisher
        if verified and (
            not ctx.goal_sandbox_run_id
            or ctx.requires_sandbox
            or not output_dir
            or not ctx.user_id
            or injected_env
            or ctx.audit_kind != "execute_in_skill"
            or not publisher
            or not ctx.document_script
            or len(args) != 4
            or args[1:3] != ["scripts/prepare.py", "--input"]
            or not (resolved / args[1]).is_file()
            or (resolved / args[1]).read_bytes() != ctx.document_script.read_bytes()
        ):
            return "Error: 이 채팅에서는 검증 후 문서 만들기를 사용할 수 없습니다."

        if verified:
            args[3] = args[3].removeprefix(f"/conversations/{ctx.thread_id}/")

        if output_dir is not None:
            await asyncio.to_thread(output_dir.mkdir, parents=True, exist_ok=True)
        diagram = (
            descriptor.slug == "diagram-design"
            and len(args) > 1
            and Path(args[1]).name == "export_png.py"
        )
        earlier = await asyncio.to_thread(_output_signatures, output_dir) if output_dir else {}
        prior_outputs = (
            earlier if document_helper or descriptor.slug == "image-generation" else None
        )
        if studio_draft:
            run = SkillRunResult(stdout=args[3], stderr="", returncode=0)
        elif diagram and not sandboxed:
            if (
                not output_dir
                or not ctx.goal_sandbox_run_id
                or injected_env
                or args[1] != "scripts/export_png.py"
            ):
                return "Error: 개인 채팅에서 연결된 도식 스킬의 내보내기 명령을 확인하세요."
            filename = await export_png(resolved, output_dir, args[2:])
            if filename.startswith("Error:"):
                return filename
            run = SkillRunResult(stdout=filename, stderr="", returncode=0)
        elif sandboxed:
            try:
                run = await _run_sandboxed(
                    ctx,
                    descriptor,
                    args,
                    skill_dir=resolved,
                    output_dir=output_dir,
                    env=env,
                    timeout_seconds=timeout_seconds,
                )
            except SkillSandboxError as exc:
                return f"Error: {exc}"
        else:
            run = await _run_on_host(args, cwd=resolved, env=env, timeout_seconds=timeout_seconds)
        if run.timed_out:
            return f"Error: script execution timed out ({timeout_seconds:g}s)."

        result = run.stdout
        if verified:
            if (
                run.returncode != 0
                or not output_dir
                or not ctx.goal_sandbox_run_id
                or not publisher
            ):
                return "Error: 문서 초안의 위치와 내용을 확인해 주세요."
            result = await publisher(output_dir, ctx.goal_sandbox_run_id, result)
            if result.startswith("Error:"):
                return result
        if run.returncode != 0:
            result += f"\nSTDERR: {run.stderr}"
        if sandboxed and output_dir is not None:
            result = result.replace(f"{skill_sandbox.OUTPUT_DIR}/", f"{output_dir}/")

        if run.returncode == 0 and ctx.audit_kind == "execute_in_skill" and ctx.user_id is not None:
            from app.services.skill_usage_service import record_chat_execution_nonfatal

            await record_chat_execution_nonfatal(
                skill_id=descriptor.id,
                inspection=descriptor.inspection,
                user_id=ctx.user_id,
                thread_id=ctx.thread_id,
                agent_id=ctx.agent_id,
                tenant_id=ctx.tenant_id,
            )

        if _path_re and str(output_dir) in result:
            result = _path_re.sub(lambda m: api_file_prefix + m.group(1), result)

        def _collect_outputs() -> list[str]:
            if output_dir is not None and output_dir.exists():
                if prior_outputs is not None:
                    if run.returncode:
                        return []
                    return [
                        name
                        for name, signature in _output_signatures(output_dir).items()
                        if prior_outputs.get(name) != signature
                        and (
                            descriptor.slug != "image-generation"
                            or Path(name).suffix.lower()
                            in {".png", ".jpeg", ".jpg", ".webp", ".gif"}
                        )
                    ]
                return [f.name for f in output_dir.iterdir() if f.is_file()]
            return []

        if studio:
            outcome = json.loads(result)
            if not isinstance(outcome, dict) or (
                outcome.get("published") is not False and not outcome.get("file")
            ):
                return (
                    "Error: 최종 파일명을 확인하지 못했습니다. 파일 목록과 검토 상태를 확인하세요."
                )
            files = [] if outcome.get("published") is False else [outcome["file"]]
        else:
            files = await asyncio.to_thread(_collect_outputs)
        if files:
            result += "\n\n"
            in_chat = ctx.thread_id and ctx.audit_kind == "execute_in_skill"
            if output_dir is not None and in_chat:
                made = await asyncio.to_thread(_output_signatures, output_dir)
                result += picture_note(
                    ctx.thread_id, (n for n in files if made.get(n) != earlier.get(n))
                )
            result += "OUTPUT_FILES: " + ", ".join(files)

        if injected_env:
            from app.marketplace.redaction import redact_credential_values

            result = redact_credential_values(result, injected_env)

        return result

    async def execute_in_skill(skill_directory: str, command: str) -> str:
        return await dispatch(ctx, skill_directory, command)

    helper_hint = ""
    if output_dir and _DOCUMENT_HELPERS.intersection(ctx.descriptors):
        helper_hint = (
            " For installed writing and diagram skills, use write_file to create "
            "/conversations/<thread_id>/.moldy-work/<file> then use "
            "$OUTPUTS_DIR/.moldy-work/<file> as the script input."
        )
        if "diagram-design" in ctx.descriptors:
            helper_hint += (
                " For diagram-design PNG when compose_studio_draft is available, instead compose "
                "HTML with kind='diagram' and use its single returned command. The app runs "
                "self_check.py and verify-geometry.py in isolation, then exports the PNG. "
                "No &&. For existing HTML files use python scripts/export_png.py "
                "$OUTPUTS_DIR/.moldy-work/diagram.html $OUTPUTS_DIR/diagram.png 2. "
                "Use a new output name."
            )
    tool_type = RootGoalSkillTool if ctx.goal_sandbox_run_id else StructuredTool
    tool = tool_type.from_function(
        coroutine=execute_in_skill,
        name="execute_in_skill",
        description=(
            "Execute an allowed Python or Node script inside a skill directory. "
            "Use this when SKILL.md instructs you to run a script. "
            + (
                "Use write_file for room result files."
                if output_dir is None
                else "Output files (images etc.) will be in OUTPUT_FILES." + helper_hint
            )
        ),
    )
    if isinstance(tool, RootGoalSkillTool):
        tool._plan_context = ctx  # noqa: SLF001
        child_ctx = replace(ctx, goal_sandbox_run_id=None)

        async def execute_as_child(skill_directory: str, command: str) -> str:
            return await dispatch(child_ctx, skill_directory, command)

        tool._child_coroutine = execute_as_child  # noqa: SLF001
    attach_parts(
        tool,
        {
            slug: skill_ref(
                {
                    "id": found.id,
                    "slug": found.slug,
                    "name": found.name,
                    "approval_default": found.approval_default,
                    ASKS_FIRST: found.asks_first,
                }
            )
            for slug, found in ctx.descriptors.items()
        },
    )
    return attach_tool_risk(tool, execute_in_skill_risk())
