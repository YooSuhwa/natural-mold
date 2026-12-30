"""Apply guardrail actions to text spans (guardrail-minimum-plan.md §3.3).

Pure functions: findings + a rule set in, the changed text and the decisions out. Overlapping
findings become one span carrying the strongest action, so no character a rule covered is
left in clear.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable
from dataclasses import dataclass

from app.guardrails.detectors import Finding
from app.guardrails.rules import ACTION_STRENGTH, Action, Rule, RuleSet, Stage

LABELS: dict[str, str] = {
    "PERSON": "이름",
    "ADDRESS": "주소",
    "PHONE": "전화번호",
    "EMAIL": "이메일",
    "RRN": "주민등록번호",
    "FRN": "외국인등록번호",
    "PASSPORT": "여권번호",
    "DRIVER_LICENSE": "운전면허번호",
    "CARD": "카드번호",
    "ACCOUNT": "계좌번호",
    "MEDICAL_INSURANCE": "건강보험번호",
    "IP": "IP 주소",
    "URL": "URL",
    "SECRET": "비밀값",
    "JAILBREAK": "지시 무시·탈옥 시도",
}
_GENERIC_LABEL = "개인정보"


@dataclass(frozen=True, slots=True)
class Decision:
    rule: str
    entity: str
    action: Action
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Applied:
    text: str
    decisions: tuple[Decision, ...]
    replaced: tuple[tuple[int, int, int], ...] = ()

    def place(self, at: int) -> int:
        """Where ``at`` in the text that was checked is now: before all that replaces its span."""
        moved = 0
        for start, end, length in self.replaced:
            if at <= start:
                break
            if at < end:
                return start + moved
            moved += length - (end - start)
        return at + moved

    @property
    def blocked(self) -> bool:
        return any(d.action == "block" for d in self.decisions)


def label(entity: str) -> str:
    return LABELS.get(entity, _GENERIC_LABEL)


def _mask(value: str, entity: str) -> str:
    if entity == "EMAIL" and "@" in value:
        local, _, domain = value.partition("@")
        return f"{local[:1]}{'*' * max(len(local) - 1, 1)}@{domain}"
    digits = [i for i, ch in enumerate(value) if ch.isdigit()]
    if len(digits) > 4:
        hidden = set(digits[:-4])
        return "".join("*" if i in hidden else ch for i, ch in enumerate(value))
    return value[:1] + "*" * max(len(value) - 1, 1)


def _hash(value: str, entity: str, key: bytes) -> str:
    digest = hmac.new(key, f"{entity}\x00{value}".encode(), hashlib.sha256).hexdigest()
    return f"[{label(entity)}:{digest[:10]}]"


def _replacement(value: str, entity: str, action: Action, hash_key: bytes) -> str:
    if action == "mask":
        return _mask(value, entity)
    if action == "hash":
        return _hash(value, entity, hash_key)
    return f"[{label(entity)}]"


def _spans(
    findings: list[Finding], rules: RuleSet, stage: Stage
) -> list[tuple[int, int, str, Rule]]:
    """Matching findings merged into non-overlapping spans with their strongest rule."""
    matched = sorted(
        (f.start, f.end, f.entity, rule)
        for f in findings
        if (rule := rules.rule_for(f.entity, f.pack, stage)) is not None
    )
    merged: list[tuple[int, int, str, Rule]] = []
    for start, end, entity, rule in matched:
        if merged and start < merged[-1][1]:
            p_start, p_end, p_entity, p_rule = merged[-1]
            stronger = ACTION_STRENGTH[rule.action] > ACTION_STRENGTH[p_rule.action]
            merged[-1] = (
                p_start,
                max(p_end, end),
                entity if stronger else p_entity,
                rule if stronger else p_rule,
            )
        else:
            merged.append((start, end, entity, rule))
    return merged


def apply(
    text: str,
    findings: list[Finding],
    rules: RuleSet,
    stage: Stage,
    hash_key: bytes,
    pseudonym: Callable[[str, str, Rule], str] | None = None,
) -> Applied:
    """``pseudonym(entity, value, rule)`` gives the conversation's pseudonym; without it a
    ``pseudonymize`` rule redacts instead (nothing could restore the value)."""
    pieces: list[str] = []
    decisions: list[Decision] = []
    replaced: list[tuple[int, int, int]] = []
    cursor = 0
    for start, end, entity, rule in _spans(findings, rules, stage):
        decisions.append(Decision(rule.id, entity, rule.action, start, end))
        pieces.append(text[cursor:start])
        value = text[start:end]
        if rule.action in ("warn", "block", "approval"):
            pieces.append(value)
        elif rule.action == "pseudonymize":
            pieces.append(pseudonym(entity, value, rule) if pseudonym else f"[{label(entity)}]")
        else:
            pieces.append(_replacement(value, entity, rule.action, hash_key))
        if pieces[-1] != value:
            replaced.append((start, end, len(pieces[-1])))
        cursor = end
    pieces.append(text[cursor:])
    return Applied("".join(pieces), tuple(decisions), tuple(replaced))


def _entity_names(decisions: tuple[Decision, ...], action: Action) -> str:
    return (
        ", ".join(sorted({label(d.entity) for d in decisions if d.action == action}))
        or "보호 대상 정보"
    )


def _subject(names: str) -> str:
    last = names[-1]
    consonant = names.endswith("URL") or (
        "가" <= last <= "힣" and (ord(last) - ord("가")) % 28 != 0
    )
    return names + ("이" if consonant else "가")


def block_notice(
    decisions: tuple[Decision, ...], stage: Stage, rules: RuleSet, *, for_display: bool = False
) -> str:
    names = _entity_names(decisions, "block")
    if stage == "tool_args" and not for_display:
        return f"도구 입력값에 포함된 {names} 때문에 도구 실행 전에 요청을 차단했습니다."
    if stage == "tool_result" and not for_display:
        return f"도구 실행이 끝났습니다. 결과에 포함된 {names} 때문에 결과를 전달하지 않았습니다."

    policy = f"‘{rules.notice_name}’ 정책에 따라"
    if stage in ("input", "llm_send"):
        return (
            f"요청에 {_subject(names)} 포함되어 {policy} 모델에 보내지 않았습니다. "
            "해당 내용을 빼고 다시 요청해 주세요."
        )
    source = {"output": "생성된 답변", "tool_args": "도구 입력값", "tool_result": "도구 결과"}[
        stage
    ]
    return f"{source}에 {_subject(names)} 포함되어 {policy} 해당 내용을 표시하지 않았습니다."


def approval_refusal(decisions: tuple[Decision, ...]) -> str:
    subject = _subject(_entity_names(decisions, "approval"))
    return (
        f"도구 입력값에 {subject} 포함되어 사용자 승인이 필요합니다. "
        "이번 실행에서는 사용자 승인을 받을 수 없어 도구 실행 전에 요청을 차단했습니다."
    )
