from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Annotated, Final, Literal
from uuid import UUID

from ko_pii.labels import ALL_LABELS
from pydantic import ConfigDict, Field, JsonValue, TypeAdapter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.config import settings
from app.guardrails.policy import (
    SETTINGS_KEY as COMPANY_GUARDRAILS_KEY,
)
from app.guardrails.policy import (
    CompanyPolicy,
    GuardrailPolicyError,
    installation_policy,
    policy_from_settings,
    template_rules,
)
from app.guardrails.rules import RuleSet, Stage
from app.models.organization import Tenant
from app.schemas.conversation_gate import (
    ROOM_GATE_PATHS,
    SETTINGS_KEY,
    WEB_PUBLISHED_KEY,
    ConversationGateConfig,
    ConversationGateUpdate,
    DisplayRestriction,
    EntityAction,
    GateMode,
    OutputHold,
    PathStatus,
    configured_policy,
)
from app.services.tenants.versioning import etag

LEGACY_LOCAL_DETECTOR_VERSION: Final = "ko-pii-1.15.2+common-kr-v1"
PREVIOUS_LOCAL_DETECTOR_VERSION: Final = "ko-pii-1.15.2+common-kr-v2"
LOCAL_DETECTOR_VERSION: Final = "ko-pii-1.15.2+common-kr-v3"
LOCAL_DETECTOR_PACKS: Final = ("common", "kr")
_GATE_REVISION: Final = "conversation-gate-v1"
_READ_KEY: Final = secrets.token_bytes(32)
_WEB_PATHS: Final = frozenset({"web_ingress", "web_output", "agent_api", "other_web"})
_KNOWN_ENTITIES: Final = frozenset(ALL_LABELS) | {"JAILBREAK", "SECRET"}
Purpose = Literal["inbox", "delivery", "preview", "input"]
Sender = Literal["user", "agent", "system", "webhook"]
Direction = Literal["ingress", "egress"]
_MINIMUM_STAGES: Final[dict[Direction, frozenset[Stage]]] = {
    "ingress": frozenset({"input", "llm_send"}),
    "egress": frozenset({"output"}),
}


def product_path_integrated(path: str) -> bool:
    """A capability of the deployed producer, separate from company configuration."""
    if path in ROOM_GATE_PATHS:
        return settings.conversation_gate_room_text_enabled
    return settings.conversation_gate_web_enabled and path in _WEB_PATHS


@dataclass(frozen=True, slots=True)
class GateScope:
    tenant_id: UUID
    org_id: UUID
    user_id: UUID
    conversation_id: UUID
    purpose: Purpose
    source: str
    path: str = "unintegrated"
    sender: Sender = "user"

    @classmethod
    def from_context(
        cls,
        context: OrgContext,
        conversation_id: UUID,
        purpose: Purpose,
        source: str,
        *,
        path: str = "unintegrated",
        sender: Sender = "user",
    ) -> GateScope:
        return cls(
            context.tenant_id,
            context.org_id,
            context.user_id,
            conversation_id,
            purpose,
            source,
            path,
            sender,
        )


def compatibility_version(tenant_id: UUID) -> str:
    return hashlib.sha256(f"{_GATE_REVISION}/unintegrated/{tenant_id.hex}".encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class CompanyMinimum:
    """Only detector packs, entity selectors and the strongest required action reach the pin."""

    __pydantic_config__ = ConfigDict(extra="forbid")
    direction: Direction
    packs: tuple[str, ...]
    entities: tuple[str, ...] | None
    action: Literal["block", "redact"]


def _minimums(company: CompanyPolicy, template: RuleSet | None) -> tuple[CompanyMinimum, ...]:
    if not template or company.mode == "off":
        return ()
    minimums: list[CompanyMinimum] = []
    for rule in template.rules:
        if company.mode != "enforced" and rule.id not in company.locked_rules:
            continue
        if rule.action in ("warn", "approval"):
            continue
        for direction, stages in _MINIMUM_STAGES.items():
            if not rule.stages.isdisjoint(stages):
                unknown_entities = (
                    rule.entities is not None and not rule.entities <= _KNOWN_ENTITIES
                )
                minimums.append(
                    CompanyMinimum(
                        direction,
                        ("unverified",) if unknown_entities else tuple(sorted(rule.packs)),
                        tuple(sorted(rule.entities))
                        if rule.entities is not None and not unknown_entities
                        else None,
                        "block" if rule.action == "block" else "redact",
                    )
                )
    return tuple(minimums)


@dataclass(frozen=True, slots=True)
class GatePolicy:
    __pydantic_config__ = ConfigDict(extra="forbid")
    tenant_id: UUID
    mode: GateMode
    action: Literal["redact", "block"] = "redact"
    detector_version: str = LOCAL_DETECTOR_VERSION
    configured_mode: GateMode = "off"
    prohibit_original: bool = False
    required_detector: Literal["common", "kr_model"] = "common"
    tenant_etag: str = ""
    template_ref: str | None = None
    published_version: int | None = None
    minimums: tuple[CompanyMinimum, ...] = ()
    entity_actions: tuple[tuple[str, EntityAction], ...] = ()
    output_hold: OutputHold = "progressive"
    display_restriction: DisplayRestriction = "protected"
    surface: Literal["room_text", "web_chat"] | None = field(default=None, kw_only=True)
    _read_mac: Annotated[bytes, Field(exclude=True)] = field(
        default=b"", repr=False, compare=False, kw_only=True
    )
    own_chat: Annotated[UUID | None, Field(exclude=True)] = field(
        default=None, repr=False, compare=False, kw_only=True
    )
    """The chat this policy shows. The random ID in its file paths is not a person's number."""

    def matches_ingress_read(self, version: str) -> bool:
        return hmac.compare_digest(
            self._read_mac, hmac.digest(_READ_KEY, version.encode(), "sha256")
        )

    @property
    def text_only_model(self) -> bool:
        """Room product commands admit only text, even when PII inspection is disabled."""
        return (
            self.surface == "room_text"
            or self.mode == "enforce"
            or (self.mode == "observe" and bool(self.minimums))
        )

    @property
    def project_output(self) -> bool:
        """Whether saved events, the screen and shared links carry the restricted view."""
        if self.surface == "room_text" or self.mode == "enforce":
            return True
        return self.mode == "observe" and (
            self.display_restriction == "protected" or bool(self.minimums)
        )

    @property
    def config(self) -> ConversationGateConfig:
        return ConversationGateConfig(
            web_mode=self.configured_mode,
            prohibit_original=self.prohibit_original,
            on_detection=self.action,
            required_detector=self.required_detector,
            entity_actions=dict(self.entity_actions),
            output_hold=self.output_hold,
            display_restriction=self.display_restriction,
        )

    async def with_config(
        self, db: AsyncSession, config: ConversationGateUpdate, *, published: bool
    ) -> GatePolicy:
        """Apply company options to the same template revision and mandatory rules."""
        from app.conversation_gate.korean_detector import pinned_detector_version

        detector = self.detector_version
        if config.required_detector != self.required_detector:
            detector = (
                LOCAL_DETECTOR_VERSION
                if config.required_detector == "common"
                else await pinned_detector_version(db)
            )
        return replace(
            self,
            mode=config.web_mode if published else "off",
            surface="web_chat" if published and self.surface != "room_text" else self.surface,
            configured_mode=config.web_mode,
            action=config.on_detection,
            detector_version=detector,
            prohibit_original=config.prohibit_original,
            required_detector=config.required_detector,
            entity_actions=tuple(sorted(config.entity_actions.items())),
            output_hold=config.output_hold,
            display_restriction=config.display_restriction,
        )

    def active_detector_packs(self) -> set[str]:
        packs: set[str] = set(LOCAL_DETECTOR_PACKS)
        if self.required_detector == "kr_model":
            packs.add("kr_model")
        return packs

    def supports_inspection(self, direction: Direction) -> bool:
        if self.required_detector == "common" and self.detector_version not in {
            LOCAL_DETECTOR_VERSION,
            PREVIOUS_LOCAL_DETECTOR_VERSION,
            LEGACY_LOCAL_DETECTOR_VERSION,
        }:
            return False
        supported = self.active_detector_packs() | {"jailbreak"}
        return all(
            supported.issuperset(rule.packs)
            for rule in self.minimums
            if rule.direction == direction
        )

    def path_status(self, path: str, *, required_detector_ready: bool | None) -> PathStatus:
        if path in ROOM_GATE_PATHS and not product_path_integrated(path):
            return "not_applied"
        if path not in _WEB_PATHS and path not in ROOM_GATE_PATHS:
            return "not_applied"
        direction = "egress" if path in {"web_output", "room_output"} else "ingress"
        if self.mode != "off" and (
            required_detector_ready is False or not self.supports_inspection(direction)
        ):
            return "paused"
        if not product_path_integrated(path):
            if self.mode == "off":
                return "not_applied"
            return "paused" if direction == "ingress" else self.mode
        if self.mode == "off" and self.configured_mode != "off":
            return "pending"
        return self.mode

    def _snapshot_fields(self) -> dict[str, JsonValue]:
        snapshot = _POLICY.dump_python(self, mode="json")
        if not self.entity_actions:
            snapshot.pop("entity_actions")
        if self.output_hold == "progressive":
            snapshot.pop("output_hold")
        if self.display_restriction == "protected":
            snapshot.pop("display_restriction")
        if self.surface is None:
            snapshot.pop("surface")
        return snapshot

    @property
    def version(self) -> str:
        snapshot = self._snapshot_fields()
        canonical = json.dumps([_GATE_REVISION, snapshot], sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()

    def accepted_versions(self) -> frozenset[str]:
        """This version and the same policy under each detector that this release replaced.

        A run that waits for a person keeps its pin over an upgrade. A company change to the policy
        still makes that run stale.
        """
        from app.conversation_gate.korean_detector import superseded_pins

        return frozenset(
            replace(self, detector_version=pin).version
            for pin in (self.detector_version, *superseded_pins(self.detector_version))
        )

    def to_snapshot(self) -> dict[str, JsonValue]:
        return {**self._snapshot_fields(), "version": self.version}

    @classmethod
    def from_snapshot(cls, tenant_id: UUID, raw: object) -> GatePolicy:
        from app.conversation_gate.decisions import GateReason, GateRejected

        try:
            if not isinstance(raw, Mapping) or {"_read_mac", "own_chat"} & raw.keys():
                raise ValueError
            fields = dict(raw)
            version = fields.pop("version")
            policy = _POLICY.validate_json(json.dumps(fields), strict=True)
        except (KeyError, ValueError, TypeError, RecursionError):
            raise GateRejected(GateReason.STALE_POLICY) from None
        if policy.tenant_id != tenant_id or policy.version != version:
            raise GateRejected(GateReason.STALE_POLICY)
        return policy


_POLICY = TypeAdapter(GatePolicy)


def _attest_read(policy: GatePolicy) -> GatePolicy:
    return replace(policy, _read_mac=hmac.digest(_READ_KEY, policy.version.encode(), "sha256"))


def new_company_gate_settings() -> dict[str, JsonValue]:
    """Only new workspaces opt in. Existing preferences and unpublished drafts stay intact."""
    mode = settings.conversation_gate_new_company_mode
    config = ConversationGateConfig(
        web_mode=mode,
        display_restriction="protected" if mode == "enforce" else "none",
        entity_actions={"PERSON": "observe", "ADDRESS": "observe"} if mode == "enforce" else {},
    )
    return {
        SETTINGS_KEY: config.model_dump(mode="json"),
        WEB_PUBLISHED_KEY: mode != "off" and product_path_integrated("web_ingress"),
    }


def web_publication(values: Mapping[str, object]) -> bool:
    """Resolve the same policy during initial inspection and under the receipt lock."""
    from app.conversation_gate.decisions import GateReason, GateRejected

    if SETTINGS_KEY not in values and WEB_PUBLISHED_KEY not in values:
        return (
            settings.conversation_gate_web_enabled
            and settings.conversation_gate_web_default_enabled
        )
    published = values.get(WEB_PUBLISHED_KEY, False)
    if type(published) is not bool or (published and SETTINGS_KEY not in values):
        raise GateRejected(GateReason.STALE_POLICY)
    return published


async def _company_settings(
    db: AsyncSession, tenant_id: UUID
) -> tuple[dict[str, JsonValue], datetime, bool]:
    from app.conversation_gate.decisions import GateReason, GateRejected

    row = (
        await db.execute(select(Tenant.settings, Tenant.updated_at).where(Tenant.id == tenant_id))
    ).one_or_none()
    if row is None or not isinstance(row.settings, dict):
        raise GateRejected(GateReason.STALE_POLICY)
    return row.settings, row.updated_at, web_publication(row.settings)


async def read_admission_policy(db: AsyncSession, tenant_id: UUID) -> GatePolicy:
    """Read the current company pin without locking, committing, or starting a run."""
    values, updated_at, published = await _company_settings(db, tenant_id)
    policy = await _resolve_policy(db, tenant_id, values, updated_at, published)
    return _attest_read(policy) if published else policy


def _room_only_default(values: Mapping[str, object]) -> bool:
    return (
        SETTINGS_KEY not in values
        and WEB_PUBLISHED_KEY not in values
        and not web_publication(values)
        and settings.conversation_gate_room_text_enabled
    )


async def company_gate_status(db: AsyncSession, tenant_id: UUID) -> tuple[GatePolicy, bool]:
    """Report the independent Room default without treating it as a web publication."""
    values, updated_at, published = await _company_settings(db, tenant_id)
    room_only = _room_only_default(values)
    policy = await _resolve_policy(db, tenant_id, values, updated_at, published or room_only)
    return policy, room_only


async def read_room_publication_policy(db: AsyncSession, tenant_id: UUID) -> GatePolicy:
    """Attest the complete company policy for Rooms, including an explicit off decision."""
    from app.conversation_gate.decisions import GateReason, GateRejected

    values, updated_at, published = await _company_settings(db, tenant_id)
    published = published or _room_only_default(values)
    policy = await _resolve_policy(db, tenant_id, values, updated_at, published)
    if not published and policy.configured_mode != "off":
        raise GateRejected(GateReason.ROLLOUT_PAUSED)
    return _attest_read(replace(policy, surface="room_text"))


async def read_private_text_policy(db: AsyncSession, tenant_id: UUID) -> GatePolicy:
    """Pin mandatory company rules even when no web inspection policy is published."""
    from app.conversation_gate.decisions import GateReason, GateRejected

    values, updated_at, published = await _company_settings(db, tenant_id)
    automatic = (
        SETTINGS_KEY not in values
        and WEB_PUBLISHED_KEY not in values
        and settings.conversation_gate_web_default_enabled
    )
    if not settings.conversation_gate_web_enabled and (published or automatic):
        raise GateRejected(GateReason.ROLLOUT_PAUSED)
    if not published:
        values = {key: value for key, value in values.items() if key != SETTINGS_KEY}
    policy = await _resolve_policy(db, tenant_id, values, updated_at, published)
    if not published and policy.minimums:
        policy = replace(policy, mode="observe")
    return _attest_read(policy)


async def current_web_ingress_policy(db: AsyncSession, tenant_id: UUID) -> GatePolicy:
    """Only published web policy applies to a new turn. Pin the company ETag in either case."""
    values, updated_at, published = await _company_settings(db, tenant_id)
    policy = (
        await _resolve_policy(db, tenant_id, values, updated_at, published)
        if published
        else GatePolicy(tenant_id=tenant_id, mode="off", tenant_etag=etag(updated_at))
    )
    return _attest_read(policy)


async def current_web_output_policy(db: AsyncSession, tenant_id: UUID) -> GatePolicy | None:
    """Keep unpublished reads independent of staged templates and detector availability."""
    values, updated_at, published = await _company_settings(db, tenant_id)
    if not published:
        return None
    return await _resolve_policy(db, tenant_id, values, updated_at, published)


async def _resolve_policy(
    db: AsyncSession,
    tenant_id: UUID,
    values: dict[str, JsonValue],
    updated_at: datetime,
    published: bool,
) -> GatePolicy:
    from app.conversation_gate.decisions import GateReason, GateRejected

    try:
        config = (
            ConversationGateConfig(web_mode="enforce", prohibit_original=True)
            if published and SETTINGS_KEY not in values
            else configured_policy(values)
        )
        if published and config.web_mode == "off":
            raise GateRejected(GateReason.STALE_POLICY)
        company = policy_from_settings(values)
        if company is None:
            if COMPANY_GUARDRAILS_KEY in values:
                raise GateRejected(GateReason.STALE_POLICY)
            company = installation_policy()
        template_ref = company.default_template
        template = (
            await template_rules(db, tenant_id, template_ref, refresh=True)
            if template_ref
            else None
        )
    except (
        GuardrailPolicyError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
    ):
        raise GateRejected(GateReason.STALE_POLICY) from None
    if template is None and (template_ref is not None or company.mode == "enforced"):
        raise GateRejected(GateReason.STALE_POLICY)
    base = GatePolicy(
        tenant_id=tenant_id,
        mode="off",
        tenant_etag=etag(updated_at),
        template_ref=template_ref,
        published_version=template.version if template else None,
        minimums=_minimums(company, template),
    )
    return await base.with_config(db, config, published=published)


def saved_content_policy(policy: GatePolicy) -> GatePolicy:
    """Blocking stops new content. A saved chat is read and continued with only the match hidden.

    The company's own minimum rules do the same, or one old secret would end the chat for good.
    """
    if policy.surface == "room_text":
        return policy
    return replace(
        policy,
        action="redact",
        entity_actions=tuple(
            (entity, "redact" if action == "block" else action)
            for entity, action in policy.entity_actions
        ),
        minimums=tuple(replace(rule, action="redact") for rule in policy.minimums),
    )


async def current_web_content_policy(db: AsyncSession, tenant_id: UUID) -> GatePolicy | None:
    values, updated_at, published = await _company_settings(db, tenant_id)
    if published:
        policy = await _resolve_policy(db, tenant_id, values, updated_at, True)
        return saved_content_policy(policy) if policy.project_output else None
    company = values.get(COMPANY_GUARDRAILS_KEY)
    if company is None or (
        isinstance(company, dict)
        and (
            company.get("mode") == "off"
            or (company.get("mode") in ("default", "open") and not company.get("locked_rules"))
        )
    ):
        return None
    active = {key: value for key, value in values.items() if key != SETTINGS_KEY}
    policy = await _resolve_policy(db, tenant_id, active, updated_at, False)
    if not policy.minimums:
        return None
    return replace(policy, mode="observe", surface="web_chat")
