"""스킬 빌더 챗 전용 도구 (스펙 AD-3).

전부 기존 함수 재사용 — 검증은 ``validate_draft_package``(+호환성), 평가 생성은
``select_eval_template``/``generate_eval_cases``. 드래프트 파일 편집 자체는
deepagents 표준 FS 도구(``write_file``/``edit_file``)가 담당하고, 여기 도구는
드래프트 디렉토리를 어댑터로 읽는다.

DB 접근은 request-scoped 세션을 장수명 스트림에 고정하지 않도록 **세션 팩토리
클로저**로 받는다 (memory 도구 선례).
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.skill_builder.eval_case_generator import generate_eval_cases
from app.agent_runtime.skill_builder.eval_schema import (
    SkillEvalFile,
    SkillEvalSchemaError,
    parse_evals_json,
)
from app.agent_runtime.skill_builder.eval_templates import select_eval_template
from app.authz.org_context import OrgContext
from app.authz.skill_builder_scope import require_skill_builder_tool_session
from app.models.skill_builder_session import SkillBuilderSession
from app.schemas.skill_builder_scope import SkillBuilderToolTarget
from app.services import skill_draft_workspace
from app.skills.validator import validate_draft_package
from app.tools.risk import ToolRiskLevel, attach_tool_risk, risk_metadata_dict

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]

EVALS_FILE_PATH = "evals/evals.json"

# AD-4 — 세션 동의("이 세션에서 계속 허용")가 허용되는 도구. finalize_skill은
# 절대 포함 금지(항상 승인 카드), requires_network 드래프트는 런타임에서 재차
# 차단된다 (``skill_draft_workspace.draft_requires_network``).
SESSION_CONSENT_ELIGIBLE_TOOLS = frozenset({"test_skill_draft"})


class _NoArgs(BaseModel):
    """인자 없는 도구용 빈 스키마."""


class _GenerateEvalsInput(BaseModel):
    intent: str | None = Field(
        default=None,
        max_length=2000,
        description=(
            "Optional one-line description of what the skill should do. "
            "Defaults to the session's original user request."
        ),
    )


class _TestSkillDraftInput(BaseModel):
    command: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description=(
            "Shell command to run inside the draft skill sandbox (e.g. "
            "'python scripts/run.py inputs/example.csv'). Only the allowlisted "
            "interpreters permitted by the skill execution policy will run."
        ),
    )


def _json_dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def build_skill_builder_tools(
    *,
    session_id: str,
    workspace_path: str,
    session_factory: SessionFactory,
    context: OrgContext,
    agent_id: str | None = None,
    credential_subject_user_id: str | None = None,
    include_runtime_tools: bool = False,
    consented_tools: Sequence[str] | None = None,
) -> list[BaseTool]:
    """빌더 세션에 바인딩된 도구 리스트.

    ``include_runtime_tools=True`` 면 ``test_skill_draft``(저장 전 드래프트
    샌드박스 실행, CODE_EXECUTION risk)와 ``finalize_skill``(확정 — 항상 승인
    카드)을 함께 붙인다 — 런타임 분기 전용. DB-free 호출자(테스트 등)는
    기본값으로 validate/generate만 받는다.
    """

    try:
        session_uuid = uuid.UUID(session_id)
    except (TypeError, ValueError):
        logger.warning("skill builder tools skipped — bad session id: %r", session_id)
        return []

    user_id = str(context.user_id)
    target = SkillBuilderToolTarget(
        session_uuid, context, workspace_path, uuid.UUID(agent_id) if agent_id else None
    )

    async def _load_session(db: AsyncSession) -> SkillBuilderSession:
        return await require_skill_builder_tool_session(db, target)

    async def _authorize() -> None:
        async with session_factory() as db:
            await _load_session(db)

    async def validate_skill() -> str:
        """드래프트를 검증하고 결과를 반환한다 (읽기 전용 + 세션에 결과 저장)."""

        await _authorize()
        try:
            files = skill_draft_workspace.load_draft_files(workspace_path)
            result = validate_draft_package(files=files)
        except Exception:  # noqa: BLE001 — 도구 에러는 모델에게 텍스트로 전달
            logger.exception("validate_skill failed (session=%s)", session_id)
            return _json_dumps(
                {"error": "validation failed unexpectedly; check draft files and retry"}
            )
        async with session_factory() as db:
            session = await _load_session(db)
            session.validation_result = result
            compatibility = result.get("compatibility_result")
            if isinstance(compatibility, dict):
                session.compatibility_result = compatibility
            await db.commit()
        return _json_dumps({"session_id": session_id, **result})

    async def generate_evals(intent: str | None = None) -> str:
        """평가 케이스를 생성해 드래프트의 ``evals/evals.json``에 기록한다."""

        effective_intent = (intent or "").strip()
        async with session_factory() as db:
            session = await _load_session(db)
            if not effective_intent:
                effective_intent = session.user_request or "general task"

        skill_md = next(
            (
                f
                for f in skill_draft_workspace.load_draft_files(workspace_path)
                if f.path == "SKILL.md"
            ),
            None,
        )
        template = select_eval_template(
            intent=effective_intent,
            draft_package={"skill_md": skill_md.content} if skill_md else None,
        )
        cases = generate_eval_cases(intent=effective_intent, template=template)
        eval_file = SkillEvalFile(name=template.label, evals=cases)
        content = json.dumps(eval_file.model_dump(mode="json"), ensure_ascii=False, indent=2)
        try:
            parse_evals_json(content)  # 스키마 가드 — 기록 전 라운드트립 검증
        except SkillEvalSchemaError:
            logger.exception("generate_evals produced invalid schema (session=%s)", session_id)
            return _json_dumps({"error": "generated evals failed schema validation"})

        target = skill_draft_workspace.resolve_workspace_dir(workspace_path) / EVALS_FILE_PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return _json_dumps(
            {
                "session_id": session_id,
                "path": EVALS_FILE_PATH,
                "template_key": template.key,
                "case_count": len(cases),
            }
        )

    async def test_skill_draft(command: str) -> str:
        """드래프트를 스킬 샌드박스에서 실행한다 (저장 전 시험, AD-3)."""

        await _authorize()
        from app.agent_runtime.skill_builder.eval_runner import run_eval_skill_command
        from app.config import settings
        from app.marketplace.skill_runtime import build_skill_runtime_context

        # 세션 동의 fail-closed 재검증(R2): 동의는 run 시작 시 "requires_network가
        # 아닌 드래프트"에만 적용되는데, 같은 턴 안에서 에이전트가
        # agents/moldy.yaml에 requires_network를 추가하면 승인 카드 없이 네트워크
        # 샌드박스가 열린다 — 실행 시점에 프로필을 다시 읽어 차단한다.
        if "test_skill_draft" in (consented_tools or ()) and (
            skill_draft_workspace.draft_requires_network(workspace_path)
        ):
            return (
                "Error: the draft now requires network access (agents/moldy.yaml), "
                "which cannot run under a session consent. Ask the user to run the "
                "test again so it goes through an explicit approval card."
            )
        files = skill_draft_workspace.load_draft_files(workspace_path)
        slug = skill_draft_workspace.draft_slug(files)
        execution_profile = skill_draft_workspace.draft_execution_profile(workspace_path)
        # fabricated descriptor — DB row 불요 (skill_evaluation_worker_state 선례).
        # ``agent_runtime_name=None`` 로 non-agent 런타임 루트 레이아웃을 강제해
        # run_eval_skill_command 의 slug 경로와 일치시킨다. thread_id 를 세션에
        # 고정하면 재실행이 같은 마운트를 wipe+copy 로 재사용하고, mtime 기반
        # runtime-root GC 가 자동으로 청소한다.
        sandbox_thread_id = f"skill-draft-{session_id}"
        draft_cfg = AgentConfig(
            provider="evaluation",
            model_name="evaluation",
            api_key=None,
            base_url=None,
            system_prompt="",
            tools_config=[],
            thread_id=sandbox_thread_id,
            agent_skills=[
                {
                    "id": session_id,
                    "slug": slug,
                    "name": slug,
                    "description": "skill draft under test",
                    "storage_path": workspace_path,
                    "execution_profile": execution_profile,
                }
            ],
            credential_subject_user_id=credential_subject_user_id,
            user_id=user_id,
            agent_id=agent_id,
            org_context=context,
        )
        try:
            data_dir = Path(settings.data_root)
            ctx = build_skill_runtime_context(
                draft_cfg,
                data_dir=data_dir,
                output_root=data_dir / "skill-draft-runs",
            )
            ctx.audit_kind = "skill_builder.draft_test"
            ctx.run_id = session_id
            return await run_eval_skill_command(ctx, skill_slug=slug, command=command)
        except Exception:  # noqa: BLE001 — 도구 에러는 모델에게 텍스트로 전달
            logger.exception("test_skill_draft failed (session=%s)", session_id)
            return "Error: draft test execution failed unexpectedly."

    tools: list[BaseTool] = [
        StructuredTool.from_function(
            coroutine=validate_skill,
            name="validate_skill",
            description=(
                "Validate the current skill draft (SKILL.md metadata, references, "
                "scripts, secrets, portable compatibility). Read-only. Run this after "
                "meaningful edits and before proposing finalization."
            ),
            args_schema=_NoArgs,
        ),
        StructuredTool.from_function(
            coroutine=generate_evals,
            name="generate_evals",
            description=(
                "Generate evaluation cases for the draft and write them to "
                "evals/evals.json inside the draft workspace. Optionally pass a short "
                "intent description; defaults to the session's original request."
            ),
            args_schema=_GenerateEvalsInput,
        ),
    ]

    async def finalize_skill() -> str:
        """드래프트를 확정한다 — 검증 재실행→secret scan→skills row+리비전 (M5)."""

        from app.services.skill_builder_finalize import finalize_draft_session

        await _authorize()
        try:
            async with session_factory() as db:
                result = await finalize_draft_session(db, session_id=session_uuid, context=context)
        except Exception:  # noqa: BLE001 — 도구 에러는 모델에게 텍스트로 전달
            logger.exception("finalize_skill failed (session=%s)", session_id)
            return _json_dumps(
                {"error_code": "FINALIZE_FAILED", "message": "finalize failed unexpectedly"}
            )
        return _json_dumps(result)

    if include_runtime_tools:
        sandbox_tool = StructuredTool.from_function(
            coroutine=test_skill_draft,
            name="test_skill_draft",
            description=(
                "Run a command against the CURRENT draft in the skill sandbox "
                "(unsaved state). Use it to try the skill on the user's examples "
                "(files under inputs/). Requires user approval before running."
            ),
            args_schema=_TestSkillDraftInput,
        )
        # AD-4 — execute_in_skill 과 동일한 CODE_EXECUTION 위험 메타. 기본
        # interrupt 정책이 이 메타에서 승인 카드를 만든다.
        attach_tool_risk(
            sandbox_tool,
            risk_metadata_dict(
                ToolRiskLevel.CODE_EXECUTION,
                allowed_decisions=("approve", "reject"),
                trigger_safe=False,
                reason="test_skill_draft runs draft skill code in the sandbox",
            ),
        )
        tools.append(sandbox_tool)

        finalize_tool = StructuredTool.from_function(
            coroutine=finalize_skill,
            name="finalize_skill",
            description=(
                "Finalize the draft into a real saved skill (re-validates, secret "
                "scan, creates or replaces the skill + revision). Always requires "
                "the user's explicit approval; never call it speculatively."
            ),
            args_schema=_NoArgs,
        )
        # AD-4 — 항상 승인 카드 (세션 동의 불가; SESSION_CONSENT_ELIGIBLE_TOOLS
        # 에 절대 포함하지 않는다).
        attach_tool_risk(
            finalize_tool,
            risk_metadata_dict(
                ToolRiskLevel.WRITE_INTERNAL,
                requires_approval=True,
                allowed_decisions=("approve", "reject"),
                trigger_safe=False,
                reason="finalize_skill persists the draft as a real skill revision",
            ),
        )
        tools.append(finalize_tool)
    return tools


__all__ = ["EVALS_FILE_PATH", "build_skill_builder_tools"]
