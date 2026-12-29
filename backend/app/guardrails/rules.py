"""Guardrail rule sets: what the middleware checks and does (guardrail-minimum-plan.md §3.3.2).

A rule is detector packs + entities + stages + an action. The middleware takes a resolved
``RuleSet`` and nothing else, so templates, company policy and agent bindings (step 4) only
have to produce one. The installation uses kr-minimum by default and
honours an explicitly empty GUARDRAIL_DEFAULT_TEMPLATE for installations opting out.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Stage = Literal["input", "llm_send", "tool_args", "tool_result", "output"]
Action = Literal["block", "approval", "redact", "hash", "pseudonymize", "mask", "warn"]

ACTION_STRENGTH: dict[Action, int] = {
    "warn": 0,
    "mask": 1,
    "pseudonymize": 2,
    "hash": 3,
    "redact": 4,
    "approval": 5,
    "block": 6,
}
PACK_FAMILIES: dict[str, frozenset[str]] = {"kr_model": frozenset({"kr_model", "kr"})}


def matches_pack(packs: tuple[str, ...], pack: str) -> bool:
    return pack in packs or any(pack in PACK_FAMILIES.get(name, ()) for name in packs)


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    packs: tuple[str, ...]
    stages: frozenset[Stage]
    action: Action
    entities: frozenset[str] | None = None
    restore_for_tools: bool = False
    pseudonym_style: Literal["tag", "natural"] = "tag"

    def matches(self, entity: str, pack: str, stage: Stage) -> bool:
        if stage not in self.stages:
            return False
        if self.entities is not None and entity not in self.entities:
            return False
        return matches_pack(self.packs, pack)


@dataclass(frozen=True, slots=True)
class RuleSet:
    template: str
    version: int
    rules: tuple[Rule, ...]
    replace_warning_history: bool = False
    display_name: str | None = None

    @property
    def notice_name(self) -> str:
        if self.display_name:
            return self.display_name
        if self.template.startswith("company:"):
            return "회사 가드레일"
        return self.template.removeprefix("builtin:")

    def packs_for(self, stage: Stage) -> tuple[str, ...]:
        names = {name for rule in self.rules if stage in rule.stages for name in rule.packs}
        return tuple(sorted(names))

    def rule_for(self, entity: str, pack: str, stage: Stage) -> Rule | None:
        """The strongest matching rule; ties go to the earlier one."""
        best: Rule | None = None
        for rule in self.rules:
            if rule.matches(entity, pack, stage) and (
                best is None or ACTION_STRENGTH[rule.action] > ACTION_STRENGTH[best.action]
            ):
                best = rule
        return best


_SEND: frozenset[Stage] = frozenset({"llm_send"})
_SEND_OUT: frozenset[Stage] = frozenset({"llm_send", "output"})
_IN: frozenset[Stage] = frozenset({"llm_send", "tool_args", "tool_result"})
_OUT: frozenset[Stage] = frozenset({"output"})
_ALL: frozenset[Stage] = _IN | _OUT
_INPUT: frozenset[Stage] = frozenset({"input"})
_IDS = frozenset(
    {"RRN", "FRN", "PASSPORT", "DRIVER_LICENSE", "CARD", "ACCOUNT", "MEDICAL_INSURANCE"}
)

BUILTIN_TEMPLATES: dict[str, RuleSet] = {
    "kr-default": RuleSet(
        "kr-default",
        4,
        (
            Rule("jailbreak", ("jailbreak",), _INPUT, "warn"),
            Rule("secrets", ("common",), _IN, "block", frozenset({"SECRET"})),
            Rule("secrets-output", ("common",), _OUT, "redact", frozenset({"SECRET"})),
            Rule("kr-identifiers", ("kr_model",), _ALL, "redact", _IDS),
            Rule(
                "contacts", ("common", "kr_model"), _SEND_OUT, "mask", frozenset({"PHONE", "EMAIL"})
            ),
            Rule(
                "people",
                ("kr_model",),
                _SEND,
                "pseudonymize",
                frozenset({"PERSON", "ADDRESS"}),
                restore_for_tools=True,
            ),
            Rule("people-output", ("kr_model",), _OUT, "warn", frozenset({"PERSON", "ADDRESS"})),
        ),
    ),
    "kr-natural": RuleSet(
        "kr-natural",
        2,
        (
            Rule("jailbreak", ("jailbreak",), _INPUT, "warn"),
            Rule("secrets", ("common",), _IN, "block", frozenset({"SECRET"})),
            Rule("secrets-output", ("common",), _OUT, "redact", frozenset({"SECRET"})),
            Rule("kr-identifiers", ("kr_model",), _ALL, "redact", _IDS),
            Rule(
                "contacts", ("common", "kr_model"), _SEND_OUT, "mask", frozenset({"PHONE", "EMAIL"})
            ),
            Rule(
                "people",
                ("kr_model",),
                _SEND,
                "pseudonymize",
                frozenset({"PERSON", "ADDRESS"}),
                restore_for_tools=True,
                pseudonym_style="natural",
            ),
            Rule("people-output", ("kr_model",), _OUT, "warn", frozenset({"PERSON", "ADDRESS"})),
        ),
    ),
    "kr-strict": RuleSet(
        "kr-strict",
        1,
        (
            Rule("jailbreak", ("jailbreak",), _INPUT, "block"),
            Rule("secrets", ("common",), _IN, "block", frozenset({"SECRET"})),
            Rule("secrets-output", ("common",), _OUT, "redact", frozenset({"SECRET"})),
            Rule("kr-identifiers", ("kr_model",), _IN, "block", _IDS),
            Rule("kr-identifiers-output", ("kr_model",), _OUT, "redact", _IDS),
            Rule(
                "contacts",
                ("common", "kr_model"),
                _SEND_OUT,
                "redact",
                frozenset({"PHONE", "EMAIL"}),
            ),
            Rule(
                "people",
                ("kr_model",),
                _SEND,
                "pseudonymize",
                frozenset({"PERSON", "ADDRESS"}),
                restore_for_tools=True,
            ),
            Rule("people-output", ("kr_model",), _OUT, "warn", frozenset({"PERSON", "ADDRESS"})),
        ),
    ),
    "common-basic": RuleSet(
        "common-basic",
        1,
        (
            Rule("jailbreak", ("jailbreak",), _INPUT, "warn"),
            Rule("secrets", ("common",), _IN, "block", frozenset({"SECRET"})),
            Rule("secrets-output", ("common",), _OUT, "redact", frozenset({"SECRET"})),
            Rule("cards", ("common",), _ALL, "redact", frozenset({"CARD"})),
            Rule("contacts", ("common",), _SEND_OUT, "mask", frozenset({"EMAIL", "IP"})),
        ),
    ),
    "kr-minimum": RuleSet(
        "kr-minimum",
        1,
        (
            Rule("jailbreak", ("jailbreak",), _INPUT, "warn"),
            Rule("tool-injection", ("tool_injection",), frozenset({"tool_result"}), "warn"),
            Rule("secrets", ("common",), _IN, "block", frozenset({"SECRET"})),
            Rule("secrets-output", ("common",), _OUT, "redact", frozenset({"SECRET"})),
            Rule("cards", ("common",), _ALL, "redact", frozenset({"CARD"})),
        ),
    ),
    "kr-observe": RuleSet(
        "kr-observe",
        3,
        (
            Rule("observe", ("common", "kr_model"), _ALL, "warn"),
            Rule("jailbreak", ("jailbreak",), _INPUT, "warn"),
        ),
    ),
}


def builtin(name: str) -> RuleSet | None:
    return BUILTIN_TEMPLATES.get(name) if name else None
