from __future__ import annotations

import json
import logging
import uuid
from functools import partial
from typing import Any, get_args

from langgraph.types import Command, interrupt
from sqlalchemy import select

from app.agent_runtime.builder.sub_agents.helpers import invoke_with_json_retry
from app.agent_runtime.builder_v3.constants import ToolNames
from app.agent_runtime.builder_v3.default_appearance import default_appearance
from app.agent_runtime.builder_v3.image_gen import builder_upload_record
from app.agent_runtime.builder_v3.interrupts import AVATAR_PROPOSAL, BUILDER_REVIEW
from app.agent_runtime.builder_v3.nodes._helpers import (
    build_phase_complete,
    close_pending_tool_card,
    ensure_todos,
    make_pending_tool_card,
    normalized_appearance,
    parse_avatar_response,
)
from app.agent_runtime.builder_v3.session_scope import require_execution_session, state_tenant
from app.agent_runtime.builder_v3.state import BuilderState
from app.authz.private_actor import PrivateResourceActor, resolve_private_actor
from app.authz.scoping import private_scope_predicate
from app.database import async_session as async_session_factory
from app.database import tenant_session
from app.exceptions import AppError
from app.models.agent import Agent
from app.schemas.office_appearance_catalog import (
    INCOMPATIBLE,
    ITEM_LABELS,
    TINT_PRESETS,
    OfficeShape,
)

logger = logging.getLogger(__name__)

SLOTS = ("tint", "shape", "top", "head", "face", "neck", "hand")
_ITEM_SLOTS = ("top", "head", "face", "neck", "hand")
_SHAPE_LABELS = {"normal": "보통", "tall": "키 큰", "chubby": "통통한", "mini": "작은"}
_FALLBACK_FACE = "glasses"
_REASON_LIMIT = 120

_SYSTEM_PROMPT = (
    "당신은 에이전트 빌더의 아바타 디자이너입니다. 에이전트의 이름, 설명, 주요 작업을 보고 "
    "3D 캐릭터의 외형 7칸을 주어진 선택지 안에서만 고릅니다. 각 칸은 반드시 목록의 id 하나이며 "
    "목록에 없는 값은 쓰지 않습니다. 소품이 필요 없는 칸은 none을 고릅니다.\n"
    '응답은 JSON 객체 하나로만 합니다: {"tint": "<색>", "shape": "<id>", "top": "<id>", '
    '"head": "<id>", "face": "<id>", "neck": "<id>", "hand": "<id>", '
    '"reason": "<고른 이유 한 문장>"}'
)


def _choices() -> dict[str, list[str]]:
    choices: dict[str, list[str]] = {
        "tint": list(TINT_PRESETS),
        "shape": list(get_args(OfficeShape)),
    }
    for slot in _ITEM_SLOTS:
        choices[slot] = [*ITEM_LABELS[slot], "none"]
    return choices


def _catalog_text() -> str:
    lines = ["색(tint): " + ", ".join(TINT_PRESETS)]
    shapes = [f"{shape}({_SHAPE_LABELS.get(shape, shape)})" for shape in get_args(OfficeShape)]
    lines.append("체형(shape): " + ", ".join(shapes))
    for slot in _ITEM_SLOTS:
        items = ", ".join(
            f"{item}({label}, {category})" for item, (label, category) in ITEM_LABELS[slot].items()
        )
        lines.append(f"{slot}: {items}, none(없음)")
    pairs = sorted(
        {tuple(sorted((key, other))) for key, others in INCOMPATIBLE.items() for other in others}
    )
    if pairs:
        lines.append("함께 고를 수 없는 조합: " + ", ".join(f"{a} + {b}" for a, b in pairs))
    return "\n".join(lines)


def _blocked(worn: dict[str, str], slot: str, item: str) -> bool:
    others = INCOMPATIBLE.get(f"{slot}/{item}", ())
    return any(f"{other}/{value}" in others for other, value in worn.items() if other != slot)


def _task(state: BuilderState, taken: list[dict[str, str]], hint: str | None) -> str:
    intent = state.get("intent") or {}
    use_cases = intent.get("use_cases") or []
    parts = [
        f"에이전트 이름: {intent.get('agent_name_ko') or intent.get('agent_name') or ''}",
        f"설명: {intent.get('agent_description') or ''}",
        f"주요 작업: {intent.get('primary_task_type') or ''}",
    ]
    if use_cases:
        parts.append("사용 사례: " + "; ".join(str(case) for case in use_cases[:5]))
    if hint:
        parts.append(f"사용자 요청: {hint}")
    parts.append("선택지:\n" + _catalog_text())
    if taken:
        parts.append(
            "다음 조합과 7칸이 모두 같으면 안 됩니다:\n"
            + "\n".join(json.dumps(outfit, ensure_ascii=False) for outfit in taken)
        )
    return "\n\n".join(parts)


def _pick(raw: Any, fallback: dict[str, str]) -> tuple[dict[str, str], str | None] | None:
    if not isinstance(raw, dict):
        return None
    choices = _choices()
    outfit: dict[str, str] = {}
    for slot in SLOTS:
        value = raw.get(slot)
        value = value.lower() if isinstance(value, str) else None
        outfit[slot] = value if value in choices[slot] else fallback[slot]
    for index, slot in enumerate(_ITEM_SLOTS):
        if _blocked({other: outfit[other] for other in _ITEM_SLOTS[:index]}, slot, outfit[slot]):
            outfit[slot] = "none"
    accessories = (outfit["head"], outfit["face"], outfit["neck"])
    if outfit["hand"] != "none" and all(item == "none" for item in accessories):
        faces = [_FALLBACK_FACE, *(face for face in ITEM_LABELS["face"] if face != _FALLBACK_FACE)]
        worn = {slot: outfit[slot] for slot in _ITEM_SLOTS}
        outfit["face"] = next((face for face in faces if not _blocked(worn, "face", face)), "none")
    reason = raw.get("reason")
    text = reason.strip()[:_REASON_LIMIT] if isinstance(reason, str) and reason.strip() else None
    return outfit, text


def _next_tint(tint: str) -> str:
    presets = list(TINT_PRESETS)
    if tint not in presets:
        return presets[0]
    return presets[(presets.index(tint) + 1) % len(presets)]


async def _existing_appearances(state: BuilderState) -> list[dict[str, str]]:
    try:
        async with tenant_session(state_tenant(state), maker=async_session_factory) as db:
            session = await require_execution_session(db, state, lock=False)
            context = await resolve_private_actor(
                db, PrivateResourceActor(session.user_id, session.org_id, session.tenant_id)
            )
            rows = await db.scalars(
                select(Agent.office_appearance).where(
                    private_scope_predicate(Agent, context),
                    Agent.office_appearance.is_not(None),
                )
            )
            outfits = [normalized_appearance(row) for row in rows]
    except AppError:
        raise
    except Exception:
        logger.warning("Phase 6 appearance lookup failed", exc_info=True)
        return []
    return [outfit for outfit in outfits if outfit is not None]


async def _select(
    state: BuilderState, excluded: list[dict[str, str]], hint: str | None
) -> tuple[dict[str, str], str | None] | None:
    fallback = default_appearance(state.get("session_id", ""))
    taken = [*excluded, *await _existing_appearances(state)]
    picked: tuple[dict[str, str], str | None] | None = None
    for _ in range(2):
        try:
            raw = await invoke_with_json_retry(_SYSTEM_PROMPT, _task(state, taken, hint))
        except Exception:
            logger.warning("Phase 6 avatar selection failed", exc_info=True)
            break
        picked = _pick(raw, fallback) or picked
        if picked is not None and picked[0] not in taken:
            return picked
    if picked is None:
        return None
    outfit, reason = picked
    return {**outfit, "tint": _next_tint(outfit["tint"])}, reason


def _untaken_default(fallback: dict[str, str], excluded: list[dict[str, str]]) -> dict[str, str]:
    outfit = dict(fallback)
    for _ in TINT_PRESETS:
        if outfit not in excluded:
            break
        outfit["tint"] = _next_tint(outfit["tint"])
    return outfit


def _hint(state: BuilderState) -> str | None:
    if state.get("last_router_decision") != "phase6_avatar_propose":
        return None
    return state.get("last_revision_message") or None


def current_appearance(state: BuilderState) -> dict[str, str]:
    proposal = state.get("avatar_proposal") or {}
    return normalized_appearance(proposal.get("appearance")) or default_appearance(
        state.get("session_id", "")
    )


async def phase6_avatar_propose(state: BuilderState) -> dict:
    excluded = list(state.get("avatar_excluded") or [])
    selected = await _select(state, excluded, _hint(state))
    appearance, reason = selected if selected is not None else (None, None)
    fallback = default_appearance(state.get("session_id", ""))
    if appearance is None and fallback in excluded:
        appearance = _untaken_default(fallback, excluded)
    card_id = str(uuid.uuid4())
    msgs, tool_call_id = make_pending_tool_card(
        ToolNames.AVATAR_PROPOSAL,
        {
            "phase": 6,
            "session_id": state.get("session_id", ""),
            "card_id": card_id,
            "proposal_revision": 1,
            "appearance": appearance,
            "reason": reason,
        },
        intro_text="에이전트에 어울리는 아바타를 만들었습니다. 확인해 주세요."
        if selected is not None
        else "아바타를 고르지 못해 기본 모습에서 색만 바꿔 보여 드립니다."
        if appearance
        else "아바타를 고르지 못해 기본 모습을 보여 드립니다.",
    )
    return {
        "messages": msgs,
        "pending_tool_call_id": tool_call_id,
        "avatar_card_id": card_id,
        "proposal_revision": 1,
        "avatar_proposal": {"appearance": appearance, "reason": reason},
        "avatar_appearance": None,
        "avatar_upload_id": None,
        "avatar_uploaded": False,
        "avatar_capture_version": None,
        "image_url": None,
        "image_skipped": False,
        "last_revision_message": None,
    }


def _summary(choice: str, appearance: dict[str, str] | None = None) -> str:
    body: dict[str, Any] = {"choice": choice}
    if appearance is not None:
        body["appearance"] = appearance
    return json.dumps(body, ensure_ascii=False)


def _finish(state: BuilderState, summary: str, done: str, **avatar: Any) -> Command:
    close_msgs = close_pending_tool_card(
        state.get("pending_tool_call_id"), ToolNames.AVATAR_PROPOSAL, summary
    )
    complete_msgs = build_phase_complete(6, ensure_todos(state), done)
    return Command(
        goto="phase7_save",
        update={
            "messages": [*close_msgs, *complete_msgs],
            "current_phase": 7,
            "image_url": None,
            "image_skipped": True,
            "pending_tool_call_id": None,
            "avatar_appearance": avatar.get("appearance"),
            "avatar_upload_id": avatar.get("upload_id"),
            "avatar_uploaded": avatar.get("uploaded", False),
            "avatar_capture_version": avatar.get("capture_version"),
        },
    )


async def phase6_avatar_wait(state: BuilderState) -> Command:
    session_id = state.get("session_id", "")
    pending = {
        "card_id": state.get("avatar_card_id"),
        "proposal_revision": state.get("proposal_revision") or 1,
        "appearance": current_appearance(state),
    }
    response = interrupt({"type": AVATAR_PROPOSAL, BUILDER_REVIEW: True, "phase": 6, **pending})
    answer = parse_avatar_response(
        response, pending, read_upload=partial(builder_upload_record, session_id)
    )
    if answer is None:
        return Command(goto="phase6_avatar_wait")
    choice = answer["choice"]
    if answer["cancelled"]:
        return _finish(
            state,
            _summary("cancelled"),
            "[Phase 6 완료] 아바타를 저장하지 않고 Phase 7: 설정 저장을 진행합니다.",
        )
    if choice == "confirm":
        return _finish(
            state,
            _summary("confirm", answer["appearance"]),
            "[Phase 6 완료] 아바타 확정. 이제 Phase 7: 설정 저장을 진행합니다.",
            appearance=answer["appearance"],
            upload_id=answer["upload_id"],
            uploaded=answer["uploaded"],
            capture_version=answer["capture_version"],
        )
    if choice == "skip":
        fallback = default_appearance(session_id)
        return _finish(
            state,
            _summary("skip", fallback),
            "[Phase 6 완료] 기본 모습으로 저장합니다. 이제 Phase 7: 설정 저장을 진행합니다.",
            appearance=fallback,
        )
    if choice == "edit":
        proposal = state.get("avatar_proposal") or {}
        return Command(
            goto="phase6_avatar_wait",
            update={
                "proposal_revision": pending["proposal_revision"] + 1,
                "avatar_proposal": {**proposal, "appearance": answer["appearance"]},
                "avatar_upload_id": None,
                "avatar_uploaded": False,
                "avatar_capture_version": None,
            },
        )
    close_msgs = close_pending_tool_card(
        state.get("pending_tool_call_id"), ToolNames.AVATAR_PROPOSAL, _summary("another")
    )
    return Command(
        goto="phase6_avatar_propose",
        update={
            "messages": close_msgs,
            "pending_tool_call_id": None,
            "avatar_excluded": [
                *(state.get("avatar_excluded") or []),
                pending["appearance"],
            ],
        },
    )
