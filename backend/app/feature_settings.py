"""Feature settings: one registry, one function that says what applies and why.

A setting is stored at most once per layer and the layers narrow from the top:

* operator      — the installation's emergency stop (an environment flag, no screen)
* company       — ``tenants.settings["features"]``
* organization  — ``organizations.settings["features"]``
* user          — ``users.preferences``

A switch is on only when every layer above leaves it on, so a lower layer can turn a
feature off but never on; saving a value the layer above does not allow is refused
(``check_storable``). Company and personal tenants share the keys and differ only in the
default. A numeric limit can be narrowed by the organization. Other choices take the
lowest layer that stored one.

When a setting changes: a running run keeps what it was built with, the next run and every
new request read the current value.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Final, Literal

from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import sandbox_controls
from app.authz.error_codes import authorization_error
from app.authz.org_context import OrgContext
from app.config import settings
from app.exceptions import ValidationError
from app.models.organization import Organization, Tenant
from app.models.user import User

Layer = Literal["operator", "company", "organization", "user"]
TenantKind = Literal["company", "personal"]
Value = bool | str
FEATURES_KEY: Final = "features"
_STORED_LAYERS: Final[tuple[Layer, ...]] = ("company", "organization", "user")
_SWITCH: Final[tuple[Value, ...]] = (False, True)


@dataclass(frozen=True, slots=True)
class Setting:
    key: str
    layers: tuple[Layer, ...]
    defaults: Mapping[TenantKind, Value]
    choices: tuple[Value, ...] = _SWITCH
    requires: tuple[str, ...] = ()
    stop_flag: str | None = None
    prerequisite_flag: str | None = None
    is_limit: bool = False
    operator_ceiling: str | None = None
    applies_to: tuple[str, ...] = ()
    enforced_while_draining: bool = False

    @property
    def is_switch(self) -> bool:
        return self.choices == _SWITCH


CHAT_EXECUTION_CONTRACT: Final = "chat.execution_contract"
MOLDY_MAIN: Final = "chat.moldy_main"
CHAT_STEER: Final = "chat.steer"
CHAT_GATE_REVIEW: Final = "chat.gate_review"
PROJECTS_ROOMS: Final = "projects.rooms"
ROOM_OFFICE: Final = "projects.rooms.office"
ROOM_PROFILE_PHOTOS: Final = "projects.rooms.profile_photos"
ROOM_MAX_ASSIGNMENTS: Final = "projects.rooms.max_assignments"
ROOM_MAX_CONCURRENT_RUNS: Final = "projects.rooms.max_concurrent_runs"
ROOM_MAX_RUNS: Final = "projects.rooms.max_runs"
ROOM_MAX_AUTO_RUNS: Final = "projects.rooms.max_auto_runs"
ROOM_MAX_ELAPSED_SECONDS: Final = "projects.rooms.max_elapsed_seconds"
ROOM_MAX_REQUEST_COST_USD: Final = "projects.rooms.max_request_cost_usd"
ROOM_MAX_SPEND_USD: Final = "projects.rooms.max_spend_usd"
ROOM_ALLOW_UNMEASURED_COST: Final = "projects.rooms.allow_unmeasured_cost"
CHAT_RUNNING_ENTER: Final = "chat.running_enter"
CHAT_PAST_CONVERSATIONS: Final = "chat.past_conversations"
CHAT_GOALS: Final = "chat.goals"
GOAL_MAX_FOLLOWUPS: Final = "chat.goals.max_followups"
GOAL_MAX_NO_PROGRESS: Final = "chat.goals.max_no_progress"
GOAL_MAX_COST_USD: Final = "chat.goals.max_cost_usd"
CHAT_WORKSPACE: Final = "chat.workspace"
WORKSPACE_IDLE_SECONDS: Final = "chat.workspace.idle_seconds"
WORKSPACE_RETENTION_SECONDS: Final = "chat.workspace.retention_seconds"
LEGACY_WORKSPACE_KEY: Final = "goal_sandbox_enabled"
CHAT_WORK_NOTIFICATIONS: Final = "chat.work_notifications"
WORK_NOTICE_DELIVERY: Final = "chat.work_notifications.delivery"
TEAM_PARENT: Final = "agents.team_parent"
TEAM_PEER: Final = "agents.team_peer"
AGENTS_ASYNC_SUBAGENTS: Final = "agents.async_subagents"
ASYNC_USER_STARTED: Final = "agents.async_subagents.user_started"
ASYNC_CHILD_INSTRUCTIONS: Final = "agents.async_subagents.child_instructions"
ASYNC_MAX_CONCURRENT: Final = "agents.async_subagents.max_concurrent"
ASYNC_MAX_OPEN: Final = "agents.async_subagents.max_open"
ASYNC_MAX_MINUTES: Final = "agents.async_subagents.max_minutes"
ASYNC_PARENT_AUTO_RUNS: Final = "agents.async_subagents.parent_auto_runs"
CONVERSATION_MESSAGES: Final = "chat.conversation_messages"
CONVERSATION_MESSAGES_RECEIVE: Final = "chat.conversation_messages.receive"


def _room_limit(
    key: str, default: str, choices: tuple[str, ...], *, enforced_while_draining: bool = False
) -> Setting:
    return Setting(
        key,
        layers=("company", "organization"),
        defaults={"personal": default, "company": default},
        choices=choices,
        is_limit=True,
        applies_to=(PROJECTS_ROOMS,),
        enforced_while_draining=enforced_while_draining,
    )


REGISTRY: Final[Mapping[str, Setting]] = {
    item.key: item
    for item in (
        Setting(
            PROJECTS_ROOMS,
            stop_flag="projects_rooms_enabled",
            layers=("company", "organization"),
            defaults={"personal": True, "company": True},
        ),
        Setting(
            ROOM_OFFICE,
            stop_flag="projects_rooms_office_enabled",
            prerequisite_flag="projects_rooms_enabled",
            layers=("company", "organization"),
            defaults={"personal": True, "company": True},
        ),
        Setting(
            ROOM_PROFILE_PHOTOS,
            layers=("company", "organization"),
            defaults={"personal": True, "company": True},
        ),
        _room_limit(ROOM_MAX_ASSIGNMENTS, "8", ("1", "2", "4", "8", "16", "32")),
        _room_limit(ROOM_MAX_CONCURRENT_RUNS, "2", ("1", "2", "4", "8")),
        _room_limit(ROOM_MAX_RUNS, "32", ("1", "2", "4", "8", "16", "32", "64", "128")),
        _room_limit(ROOM_MAX_AUTO_RUNS, "5", ("1", "3", "5", "10", "20")),
        _room_limit(
            ROOM_MAX_ELAPSED_SECONDS,
            "86400",
            ("60", "600", "3600", "21600", "86400", "604800"),
            enforced_while_draining=True,
        ),
        _room_limit(
            ROOM_MAX_REQUEST_COST_USD,
            "5",
            ("1", "2", "5", "10", "20", "50", "100"),
            enforced_while_draining=True,
        ),
        _room_limit(
            ROOM_MAX_SPEND_USD,
            "50",
            ("1", "5", "10", "20", "50", "100", "500"),
            enforced_while_draining=True,
        ),
        Setting(
            ROOM_ALLOW_UNMEASURED_COST,
            layers=("company", "organization"),
            defaults={"personal": True, "company": True},
        ),
        Setting(
            CHAT_EXECUTION_CONTRACT,
            layers=("company", "organization"),
            defaults={"personal": True, "company": True},
        ),
        Setting(
            MOLDY_MAIN,
            layers=("company", "organization", "user"),
            defaults={"personal": True, "company": True},
        ),
        Setting(
            CHAT_STEER,
            layers=("company", "organization"),
            defaults={"personal": True, "company": True},
            stop_flag="chat_steer_enabled",
        ),
        Setting(
            CHAT_PAST_CONVERSATIONS,
            layers=("company", "organization", "user"),
            defaults={"personal": True, "company": False},
        ),
        Setting(
            CHAT_GOALS,
            layers=("company", "organization"),
            defaults={"personal": True, "company": True},
            stop_flag="conversation_goals_enabled",
        ),
        Setting(
            GOAL_MAX_FOLLOWUPS,
            layers=("company", "organization"),
            defaults={"personal": "3", "company": "3"},
            choices=("1", "2", "3", "5", "10"),
            is_limit=True,
            applies_to=(CHAT_GOALS,),
        ),
        Setting(
            GOAL_MAX_NO_PROGRESS,
            layers=("company", "organization"),
            defaults={"personal": "3", "company": "3"},
            choices=("1", "2", "3", "5"),
            is_limit=True,
            applies_to=(CHAT_GOALS,),
        ),
        Setting(
            GOAL_MAX_COST_USD,
            layers=("company", "organization"),
            defaults={"personal": "20", "company": "20"},
            choices=("1", "2", "5", "10", "20", "50", "100"),
            is_limit=True,
            applies_to=(CHAT_GOALS,),
        ),
        Setting(
            CHAT_WORKSPACE,
            layers=("organization",),
            defaults={"personal": False, "company": False},
            stop_flag="goal_sandbox_enabled",
            prerequisite_flag="skill_sandbox_enabled",
        ),
        Setting(
            WORKSPACE_IDLE_SECONDS,
            layers=("organization",),
            defaults={"personal": "600", "company": "600"},
            choices=("15", "30", "60", "120", "300", "600", "1800", "3600"),
            is_limit=True,
            operator_ceiling="goal_sandbox_idle_seconds",
            applies_to=(CHAT_WORKSPACE,),
        ),
        Setting(
            WORKSPACE_RETENTION_SECONDS,
            layers=("organization",),
            defaults={"personal": "1800", "company": "1800"},
            choices=("60", "120", "300", "600", "900", "1800", "3600", "7200"),
            is_limit=True,
            operator_ceiling="goal_sandbox_retention_seconds",
            applies_to=(CHAT_WORKSPACE,),
        ),
        Setting(
            CHAT_WORK_NOTIFICATIONS,
            layers=("company", "organization"),
            defaults={"personal": True, "company": True},
            stop_flag="chat_work_notifications_enabled",
        ),
        Setting(
            TEAM_PARENT,
            layers=("company", "organization"),
            defaults={"personal": True, "company": True},
            stop_flag="inbox_agent_sources_enabled",
            prerequisite_flag="team_messaging_enabled",
        ),
        Setting(
            TEAM_PEER,
            layers=("company", "organization"),
            defaults={"personal": True, "company": True},
            stop_flag="inbox_agent_sources_enabled",
            prerequisite_flag="team_messaging_enabled",
        ),
        Setting(
            AGENTS_ASYNC_SUBAGENTS,
            layers=("company", "organization"),
            defaults={"personal": True, "company": True},
            stop_flag="independent_chat_jobs_enabled",
        ),
        Setting(
            ASYNC_USER_STARTED,
            layers=("company", "organization"),
            defaults={"personal": True, "company": True},
            requires=(AGENTS_ASYNC_SUBAGENTS,),
        ),
        Setting(
            ASYNC_CHILD_INSTRUCTIONS,
            layers=("company", "organization"),
            defaults={"personal": True, "company": True},
            requires=(AGENTS_ASYNC_SUBAGENTS,),
            stop_flag="child_tasks_enabled",
        ),
        Setting(
            ASYNC_MAX_CONCURRENT,
            layers=("company", "organization"),
            defaults={"personal": "3", "company": "3"},
            choices=("1", "2", "3", "5", "10"),
            is_limit=True,
            applies_to=(AGENTS_ASYNC_SUBAGENTS,),
        ),
        Setting(
            ASYNC_MAX_OPEN,
            layers=("company", "organization"),
            defaults={"personal": "20", "company": "20"},
            choices=("5", "10", "20", "50"),
            is_limit=True,
            applies_to=(AGENTS_ASYNC_SUBAGENTS,),
        ),
        Setting(
            ASYNC_MAX_MINUTES,
            layers=("company", "organization"),
            defaults={"personal": "30", "company": "30"},
            choices=("10", "30", "60", "120"),
            is_limit=True,
            applies_to=(AGENTS_ASYNC_SUBAGENTS,),
        ),
        Setting(
            ASYNC_PARENT_AUTO_RUNS,
            layers=("company", "organization"),
            defaults={"personal": "5", "company": "5"},
            choices=("1", "3", "5", "10"),
            is_limit=True,
            applies_to=(AGENTS_ASYNC_SUBAGENTS, CONVERSATION_MESSAGES),
        ),
        Setting(
            CONVERSATION_MESSAGES,
            layers=("company", "organization"),
            defaults={"personal": True, "company": False},
            stop_flag="inbox_agent_sources_enabled",
        ),
        Setting(
            CONVERSATION_MESSAGES_RECEIVE,
            layers=("user",),
            defaults={"personal": False, "company": False},
            requires=(CONVERSATION_MESSAGES,),
        ),
        Setting(
            WORK_NOTICE_DELIVERY,
            layers=("user",),
            defaults={"personal": "all", "company": "all"},
            choices=("all", "needs_me", "off"),
        ),
        Setting(
            CHAT_GATE_REVIEW,
            layers=("user",),
            defaults={"personal": False, "company": False},
        ),
        Setting(
            CHAT_RUNNING_ENTER,
            layers=("user",),
            defaults={"personal": "queue", "company": "queue"},
            choices=("queue", "steer"),
        ),
    )
}


STANDARD_FEATURES: Final = frozenset(
    {
        PROJECTS_ROOMS,
        ROOM_OFFICE,
        CHAT_STEER,
        CHAT_GOALS,
        CHAT_WORK_NOTIFICATIONS,
        AGENTS_ASYNC_SUBAGENTS,
    }
)


@dataclass(frozen=True, slots=True)
class Stored:
    """What each layer has saved, for one user in one organization."""

    kind: TenantKind = "company"
    company: Mapping[str, object] = field(default_factory=dict)
    organization: Mapping[str, object] = field(default_factory=dict)
    user: Mapping[str, object] = field(default_factory=dict)
    workspace_ready: bool | None = None
    personal_workspace: bool = False
    legacy_company: bool = False
    legacy_goal_org: bool = False

    def default_for(self, setting: Setting) -> Value:
        if self.legacy_company and setting.key in STANDARD_FEATURES:
            return (
                setting.key == CHAT_GOALS
                and self.legacy_goal_org
                and self.at("organization", setting) is None
            )
        if setting.key == CHAT_WORKSPACE and self.personal_workspace:
            return True
        return setting.defaults[self.kind]

    def at(self, layer: Layer, setting: Setting) -> Value | None:
        """The layer's saved value, or ``None`` when it saved nothing usable."""
        if layer not in setting.layers or layer == "operator":
            return None
        value = getattr(self, layer).get(setting.key)
        return value if isinstance(value, (bool, str)) and value in setting.choices else None


@dataclass(frozen=True, slots=True)
class Effective:
    key: str
    value: Value
    source: Layer | Literal["default"]
    blocked_by: Layer | None = None
    reason: str | None = None


def tenant_kind(tenant_settings: Mapping[str, object] | None) -> TenantKind:
    return "personal" if (tenant_settings or {}).get("kind") == "personal" else "company"


def _features(container: Mapping[str, object] | None) -> Mapping[str, object]:
    stored = (container or {}).get(FEATURES_KEY)
    return stored if isinstance(stored, Mapping) else {}


def with_feature(
    container: Mapping[str, JsonValue] | None, key: str, value: Value | None
) -> dict[str, JsonValue]:
    current = (container or {}).get(FEATURES_KEY)
    features = dict(current) if isinstance(current, dict) else {}
    if value is None:
        features.pop(key, None)
    else:
        features[key] = value
    updated = {**(container or {}), FEATURES_KEY: features}
    if key == CHAT_WORKSPACE:
        if isinstance(value, bool):
            updated[LEGACY_WORKSPACE_KEY] = value
        else:
            updated.pop(LEGACY_WORKSPACE_KEY, None)
    return updated


def stored_values(
    tenant_settings: Mapping[str, object] | None,
    org_settings: Mapping[str, object] | None = None,
    user_preferences: Mapping[str, object] | None = None,
    *,
    legacy_goal_org: bool = False,
) -> Stored:
    organization = _features(org_settings)
    legacy_workspace = (org_settings or {}).get(LEGACY_WORKSPACE_KEY)
    if CHAT_WORKSPACE not in organization and isinstance(legacy_workspace, bool):
        organization = {**organization, CHAT_WORKSPACE: legacy_workspace}
    return Stored(
        kind=tenant_kind(tenant_settings),
        legacy_company=tenant_kind(tenant_settings) == "company"
        and (tenant_settings or {}).get("feature_defaults") == "legacy",
        legacy_goal_org=legacy_goal_org,
        company=_features(tenant_settings),
        organization=organization,
        user=user_preferences or {},
    )


def _first_off(setting: Setting, stored: Stored) -> tuple[Layer | None, Layer | None]:
    """The topmost layer that has the switch off, and the lowest layer that stored a value."""
    saved: Layer | None = None
    for layer in _STORED_LAYERS:
        value = stored.at(layer, setting)
        if value is not None:
            saved = layer
        elif layer == setting.layers[0]:
            value = stored.default_for(setting)
        if value is False:
            return layer, saved
    return None, saved


def allowed_above(
    setting: Setting, layer: Layer, stored: Stored, *, registry: Mapping[str, Setting] = REGISTRY
) -> bool:
    """Whether this layer may enable the switch under the current restrictions."""
    if _operator_stopped(setting):
        return False
    if any(decide(key, stored, registry=registry).value is not True for key in setting.requires):
        return False
    if layer == setting.layers[0]:
        return True
    if (
        setting.key == CHAT_GOALS
        and stored.legacy_company
        and stored.at("company", setting) is None
    ):
        return False
    above = replace(stored, organization=stored.organization if layer == "user" else {}, user={})
    return _first_off(setting, above)[0] is None


def _operator_stopped(setting: Setting) -> bool:
    return any(
        flag is not None and not getattr(settings, flag)
        for flag in (setting.stop_flag, setting.prerequisite_flag)
    )


def _parent_limit(setting: Setting, stored: Stored) -> Effective:
    if setting.operator_ceiling is not None:
        value = getattr(settings, setting.operator_ceiling)
        policy = sandbox_controls.override()
        if policy is not None:
            if setting.key == WORKSPACE_IDLE_SECONDS:
                value = policy.idle
            elif setting.key == WORKSPACE_RETENTION_SECONDS:
                value = policy.retention
        return Effective(setting.key, str(value), "operator")
    value = stored.at("company", setting)
    if value is None:
        return Effective(setting.key, setting.defaults[stored.kind], "default")
    return Effective(setting.key, value, "company")


def limit_choices(setting: Setting, layer: Layer, stored: Stored) -> tuple[str, ...]:
    choices = tuple(str(value) for value in setting.choices)
    if layer == "organization" and setting.is_limit:
        ceiling = int(_parent_limit(setting, stored).value)
        return tuple(value for value in choices if int(value) <= ceiling)
    return choices


def decide(
    key: str, stored: Stored, *, registry: Mapping[str, Setting] = REGISTRY, _depth: int = 0
) -> Effective:
    """The value that applies, the layer that decided it and, when off, what blocks it."""
    if (
        key == ASYNC_CHILD_INSTRUCTIONS
        and stored.legacy_company
        and settings.team_messaging_enabled
    ):
        stored = replace(stored, legacy_company=False)
    setting = registry[key]
    if setting.is_limit:
        ceiling = _parent_limit(setting, stored)
        org = stored.at("organization", setting)
        if org is not None and int(org) <= int(ceiling.value):
            return Effective(key, org, "organization")
        return ceiling
    if not setting.is_switch:
        for layer in reversed(_STORED_LAYERS):
            if (value := stored.at(layer, setting)) is not None:
                return Effective(key, value, layer)
        return Effective(key, setting.defaults[stored.kind], "default")
    if _operator_stopped(setting):
        return Effective(key, False, "operator", "operator", "operator_stop")
    if key == CHAT_WORKSPACE and stored.workspace_ready is False:
        return Effective(key, False, "operator", None, "workspace_not_ready")
    for needed in setting.requires:
        above = decide(needed, stored, registry=registry, _depth=_depth + 1) if _depth < 8 else None
        if above is None or above.value is not True:
            blocked = above.blocked_by if above is not None else None
            return Effective(key, False, blocked or "default", blocked, f"requires:{needed}")
    off, saved = _first_off(setting, stored)
    if off is not None:
        return Effective(key, False, saved or "default", off, f"{off}_off")
    return Effective(key, True, saved or "default")


def check_storable(
    key: str,
    layer: Layer,
    value: object,
    stored: Stored,
    *,
    registry: Mapping[str, Setting] = REGISTRY,
) -> Value | None:
    """``value`` as it will be stored at ``layer`` (``None`` clears it), or a 422.

    Turning a switch on below a layer that has it off is refused: the value would not take
    effect now, and would silently start to when the layer above changes its mind.
    """
    setting = registry.get(key)
    if setting is None or layer not in setting.layers or layer == "operator":
        raise ValidationError("SETTING_UNKNOWN", "이 계층에서 바꿀 수 없는 설정입니다")
    if value is None:
        return None
    if not isinstance(value, (bool, str)) or value not in setting.choices:
        raise ValidationError("SETTING_VALUE_INVALID", "설정에 넣을 수 없는 값입니다")
    if setting.is_limit and layer == "organization":
        ceiling = int(_parent_limit(setting, stored).value)
        if int(value) > ceiling:
            if setting.operator_ceiling is not None:
                raise ValidationError("SETTING_EXCEEDS_PARENT", "설치 운영 한도를 넘길 수 없습니다")
            raise authorization_error(
                "limit_exceeds_parent",
                {"scope": "org", "parent_scope": "tenant", "parent_limit": ceiling},
            )
    if value is True and not allowed_above(setting, layer, stored, registry=registry):
        raise ValidationError("SETTING_EXCEEDS_PARENT", "상위 설정에서 꺼 둔 기능은 켤 수 없습니다")
    return value


def numeric_limit(key: str, stored: Stored) -> int:
    """Read the same effective cap the settings APIs return."""
    return int(decide(key, stored).value)


async def effective_limit(db: AsyncSession, key: str, context: OrgContext) -> int:
    return numeric_limit(key, await load_stored(db, context))


async def load_stored(db: AsyncSession, context: OrgContext) -> Stored:
    mine = select(User.preferences).where(User.id == context.user_id).scalar_subquery()
    row = (
        await db.execute(
            select(Tenant.settings, Organization.settings, mine)
            .join(Organization, Organization.tenant_id == Tenant.id)
            .where(Tenant.id == context.tenant_id, Organization.id == context.org_id)
        )
    ).one_or_none()
    if row is None:
        return Stored(legacy_company=True)
    return stored_values(*row, legacy_goal_org=context.org_id in settings.conversation_goal_org_ids)


async def effective_setting(db: AsyncSession, key: str, context: OrgContext) -> Effective:
    """What applies to this user in this organization right now."""
    return decide(key, await load_stored(db, context))


def limit_in_use(setting: Setting, stored: Stored) -> Effective | None:
    """Return the disabled switch when its limit applies to neither new nor draining runs."""
    off: Effective | None = None
    for key in setting.applies_to:
        state = decide(key, stored)
        if state.value is True or (
            setting.enforced_while_draining and state.reason != "operator_stop"
        ):
            return None
        off = off or state
    return off


async def user_history_permitted(db: AsyncSession, ctx: OrgContext) -> bool:
    """For the current thread and explicitly attached titles only, never model lookup tools."""
    stored = await load_stored(db, ctx)
    flag = decide(CHAT_PAST_CONVERSATIONS, stored)
    setting = REGISTRY[CHAT_PAST_CONVERSATIONS]
    return flag.value is True or (
        flag.source == "default"
        and flag.reason == "company_off"
        and all(stored.at(layer, setting) is not False for layer in setting.layers)
    )


async def child_instructions_allowed(db: AsyncSession, context: OrgContext) -> bool:
    """Whether a run of this user may open child tasks that take instructions (F04)."""
    return (await effective_setting(db, ASYNC_CHILD_INSTRUCTIONS, context)).value is True


_REPORT_ONLY_NOTICES: Final = frozenset({"chat_task.completed", "chat_goal.completed"})


async def work_notices_permitted(
    db: AsyncSession, context: OrgContext, kind: str | None = None
) -> bool:
    """Whether the company and the organization leave work notices on for this user, and
    whether the user takes a notice of ``kind`` (``None``: any notice at all).

    The installation's stop is not part of it: it stops new notices where they are
    queued, and notices queued before it are still delivered under this policy.
    """
    stored = await load_stored(db, context)
    off, _ = _first_off(REGISTRY[CHAT_WORK_NOTIFICATIONS], stored)
    if off is not None:
        return False
    delivery = decide(WORK_NOTICE_DELIVERY, stored).value
    if delivery == "off":
        return False
    return not (delivery == "needs_me" and kind in _REPORT_ONLY_NOTICES)
