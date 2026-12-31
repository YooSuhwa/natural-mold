"""``ConnectionGuardMiddleware`` — the pre-call check of plan 11.4 (F-07).

* ``aafter_model`` (before the ToolNode) looks at every tool call of the last
  ``AIMessage`` at once: calls outside the run's plan get a typed refusal ToolMessage
  (same ``tool_call_id``, so the ToolNode skips them; allowed siblings run unchanged),
  then the credentials of the remaining calls are re-read. Only a visible credential
  that is not usable (anything but ``active``/``auth_needed`` — ``auth_needed`` keeps
  F-05's refresh path) or a per_user binding that disappeared is a problem; an unknown
  state skips the pre-check (the leaf call fails closed). Problems become ONE
  ``auth_required`` interrupt before anything runs.
* ``abefore_model`` (after the ToolNode, all siblings finished) lifts the F-12
  ``mcp_auth_error`` artifacts of the step into ONE bundled interrupt, so nothing is
  interrupted inside the ToolNode (no re-execution of finished siblings on resume).
* ``awrap_tool_call`` is the last re-check: refused names, tools the graph does not
  know, and a fresh FGA decision for credentialed calls on rows the run does not own.

Modes (``ConnectionGuardPolicy.mode``): ``interrupt`` (user-facing root run), ``raise``
(triggers, invoke API: ``ConnectionBlockedError(auth_required)`` ends the run blocked),
``refuse`` (subagent graphs: pre-call problems are ``auth_required`` refusals, post-call
auth errors stay error ToolMessages; never an interrupt or a raise — the subagent runs
inside the parent's ToolNode; a watching parent run keeps their connection requirements,
``watch_refused_connections``). ``fixable_by=owner`` problems never interrupt the runner:
personal runs notify the owner once per (run, credential). Every interrupt carries ``attempt``
(1, 2, ... within one node execution) because LangGraph derives the interrupt id from the
task namespace, so a still-broken ``retry`` re-asks under the same id. Resume (11.5):
``retry`` re-reads (pre-call) or lets the model call again on the re-resolved run
(post-call), ``skip`` answers the calls as skipped, ``cancel`` ends the run. A skipped
service's calls are answered the same way, without asking again, until the user's next
message.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from langchain.agents.middleware import AgentMiddleware, AgentState, hook_config
from langchain.agents.middleware.types import ToolCallRequest
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langchain_core.messages.tool import ToolCall
from langchain_core.tools import BaseTool
from langgraph.config import get_config
from langgraph.runtime import Runtime
from langgraph.types import Command

from app.agent_runtime.runtime.connection_guard_items import (
    ARTIFACT_KEY,
    MCP_AUTH_ARTIFACT_KEY,
    ConnectionBlockedError,
    auth_interrupt_of,
    bundle,
    note_refused_connections,
    notify_owner,
    refusal,
    resolved,
    watching_refused_connections,
)
from app.agent_runtime.runtime.connection_guard_policy import (
    ConnectionGuardPolicy,
    GuardMode,
    build_connection_guard_policy,
)
from app.agent_runtime.runtime.connection_guard_resume import ask, recorded_answers
from app.authz.runtime_access_planner import runtime_access_enforced

logger = logging.getLogger(__name__)
GUARD_NAME = "ConnectionGuardMiddleware"
GUARD_PIN_KEY = "connection_guard_installed"
SUBAGENT_GUARD_PIN_KEY = "subagent_connection_guard_installed"
HELD_GUARD_KEY = "_moldy_connection_guard"
Problem = tuple[ToolCall, str, dict[str, Any]]


def _last_step(messages: Sequence[AnyMessage]) -> tuple[AIMessage | None, list[ToolMessage]]:
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if isinstance(message, AIMessage):
            trailing = [m for m in messages[index + 1 :] if isinstance(m, ToolMessage)]
            return message, trailing
    return None, []


USABLE = frozenset({"active", "auth_needed"})
SKIPPED = {"code": "skipped"}


def _asks_only(resources: set[object], *items: Mapping[str, Any]) -> bool:
    return all(item.get("resource_id") in resources for item in items)


def _run_key() -> str:
    try:
        configurable = get_config().get("configurable", {})
    except RuntimeError:
        return "unknown"
    return str(configurable.get("moldy_run_id") or configurable.get("thread_id") or "unknown")


class ConnectionGuardMiddleware(AgentMiddleware):
    def __init__(self, policy: ConnectionGuardPolicy) -> None:
        super().__init__()
        self.policy = policy
        self.skill_preflight: Any = None
        self._name = GUARD_NAME

    @property
    def name(self) -> str:
        return self._name

    @property
    def _tenants(self) -> dict[str, str]:
        """Company of each guarded credential (owner notifications use tenant sessions)."""
        return {t.credential_id: t.tenant_id for t in self.policy.guarded.values() if t.tenant_id}

    def take_slot(self, name: str) -> None:
        """Run in another middleware's stack slot (``connection_guard_order``)."""
        self._name = name

    @hook_config(can_jump_to=["end"])
    async def aafter_model(self, state: AgentState, runtime: Runtime) -> dict[str, Any] | None:
        ai, answered = _last_step(state["messages"])
        if ai is None or not ai.tool_calls:
            return None
        early = (
            await self.skill_preflight.evaluate(state, preflight=True)
            if self.skill_preflight
            else None
        )
        blocked = early["messages"] if early else []
        done = {message.tool_call_id for message in [*answered, *blocked]}
        pending = [call for call in ai.tool_calls if call["id"] not in done]
        refused = [refusal(c, code) for c in pending if (code := self.policy.denied.get(c["name"]))]
        skip = {message.tool_call_id for message in refused}
        pending = [call for call in pending if call["id"] not in skip]
        messages: list[ToolMessage] = [*blocked, *refused]
        jump: str | None = None
        problems, attempt, recorded = await self._problems(pending), 0, recorded_answers()
        skipped = self._skipped(state["messages"])
        messages += [refusal(c, "skipped") for c, _, item in problems if _asks_only(skipped, item)]
        problems = [problem for problem in problems if not _asks_only(skipped, problem[2])]
        while problems or attempt < recorded:
            done |= {message.tool_call_id for message in messages}
            owner = [p for p in problems if p[2]["fixable_by"] == "owner"]
            owner = [p for p in owner if p[0]["id"] not in done]
            if self.policy.notify_connection_owners:
                await notify_owner([i for _, _, i in owner], run=_run_key(), tenants=self._tenants)
            messages += [refusal(call, "owner_reconnect_required") for call, _, _ in owner]
            mine = [p for p in problems if p[2]["fixable_by"] != "owner"]
            if self.policy.mode == "refuse":
                note_refused_connections(
                    ((reason, item) for _, reason, item in [*owner, *mine]),
                    requester_user_id=self.policy.actor_user_id,
                )
            payload = bundle((reason, item) for _, reason, item in mine)
            if payload is None and (self.policy.mode != "interrupt" or attempt >= recorded):
                break
            if self.policy.mode == "raise" and payload is not None:
                raise ConnectionBlockedError(payload)
            if self.policy.mode == "refuse":
                messages += [refusal(call, "auth_required") for call, _, _ in mine]
                break
            decision, attempt = ask(payload or {}, attempt, recorded)
            asked = [c for c, _, _ in mine] or [
                c
                for c in pending
                if c["name"] in self.policy.guarded
                or self.policy.resources.get(c["name"], ("", ""))[0] == "provider"
            ]
            if decision in ("retry", None):
                problems = await self._problems(asked)
                continue
            calls = asked if decision == "skip" else pending
            done |= {message.tool_call_id for message in messages}
            code = "skipped" if decision == "skip" else "cancelled"
            messages += [refusal(call, code) for call in calls if call["id"] not in done]
            jump = "end" if decision == "cancel" else None
            break
        if not messages and jump is None:
            return None
        update: dict[str, Any] = {"messages": messages}
        if jump is not None:
            update["jump_to"] = jump
        return update

    async def _problems(self, calls: Sequence[ToolCall]) -> list[Problem]:
        problems: list[Problem] = [
            (call, "expired" if item["connect"].get("profile_id") else "missing", item)
            for call in calls
            if (item := self.policy.missing_profiles.get(call["name"])) is not None
        ]
        targets = [(c, t) for c in calls if (t := self.policy.guarded.get(c["name"])) is not None]
        if not targets:
            return problems
        try:
            states = await self.policy.read_states([tool for _, tool in targets])
        except Exception:
            return problems
        actor = self.policy.actor_user_id
        for call, tool in targets:
            state = states.get(tool.name)
            if state is None:
                continue
            if state.status not in USABLE:
                reason = "expired" if state.status == "expired" else "auth_needed"
                mine = state.user_id is not None and state.user_id == actor
                kind = "oauth" if "oauth" in state.definition_key else "api_key"
            elif tool.credential_mode == "per_user" and state.bound is False:
                reason, kind = "auth_needed", "binding"
                mine = tool.account_user_id is not None and tool.account_user_id == actor
            else:
                continue
            item = {
                "resource_type": tool.resource_type,
                "resource_id": tool.resource_id,
                "resource_name": tool.resource_name,
                "tool_names": [tool.name],
                "credential_id": tool.credential_id,
                "fixable_by": "me" if mine else "owner",
                "connect": {"kind": kind},
            }
            if state.definition_key:
                item["definition_key"] = state.definition_key
            problems.append((call, reason, item))
        return problems

    @hook_config(can_jump_to=["end"])
    async def abefore_model(self, state: AgentState, runtime: Runtime) -> dict[str, Any] | None:
        messages = state["messages"]
        if not messages or not isinstance(messages[-1], ToolMessage):
            return None
        if self.policy.mode == "refuse":
            if watching_refused_connections():
                self._note_refused_results(messages)
            return None
        _, trailing = _last_step(messages)
        asked = [
            (m, p)
            for m in trailing
            if (p := auth_interrupt_of(m, resource=self._resource(m.name))) is not None
        ]
        if not asked:
            return None
        skipped = self._skipped(messages)
        again = [m for m, p in asked if _asks_only(skipped, *p["items"])]
        asked = [(m, p) for m, p in asked if not _asks_only(skipped, *p["items"])]
        mine = [(m, p) for m, p in asked if any(i["fixable_by"] != "owner" for i in p["items"])]
        mine_ids = {id(m) for m, _ in mine}
        owner = [i for _, p in asked for i in p["items"] if i["fixable_by"] == "owner"]
        if self.policy.notify_connection_owners:
            await notify_owner(owner, run=_run_key(), tenants=self._tenants)
        owner_only = [m for m, _ in asked if id(m) not in mine_ids]
        replaced = [
            *(resolved(m, "skipped") for m in again),
            *(resolved(m, "owner_reconnect_required") for m in owner_only),
        ]
        payload = bundle(
            (p["reason"], i) for _, p in mine for i in p["items"] if i["fixable_by"] != "owner"
        )
        if payload is None:
            return {"messages": replaced} if replaced else None
        if self.policy.mode == "raise":
            raise ConnectionBlockedError(payload)
        attempt, recorded = 0, recorded_answers()
        while True:
            decision, attempt = ask(payload, attempt, recorded)
            if decision is None or (decision == "retry" and await self._still_broken(payload)):
                continue
            break
        code = {"retry": "reconnected", "skip": "skipped", "cancel": "cancelled"}[decision]
        update: dict[str, Any] = {"messages": [*replaced, *(resolved(m, code) for m, _ in mine)]}
        if decision == "cancel":
            update["jump_to"] = "end"
        return update

    def _note_refused_results(self, messages: Sequence[AnyMessage]) -> None:
        """A subagent's post-call auth errors stay error results; their requirements go to
        the watching parent run like the pre-call refusals'."""
        _, trailing = _last_step(messages)
        asked = [
            p
            for m in trailing
            if (p := auth_interrupt_of(m, resource=self._resource(m.name))) is not None
        ]
        note_refused_connections(
            ((p.get("reason"), item) for p in asked for item in p.get("items") or ()),
            requester_user_id=self.policy.actor_user_id,
        )

    def _resource(self, name: str | None) -> tuple[str, str] | None:
        return self.policy.resources.get(name or "")

    def _skipped(self, messages: Sequence[AnyMessage]) -> set[object]:
        """The ids of the services the user went on without since their last message."""
        found: set[object] = set()
        for message in reversed(messages):
            if isinstance(message, HumanMessage):
                break
            artifact = message.artifact if isinstance(message, ToolMessage) else None
            if not isinstance(artifact, Mapping) or artifact.get(ARTIFACT_KEY) != SKIPPED:
                continue
            auth = artifact.get(MCP_AUTH_ARTIFACT_KEY)
            resource = self._resource(message.name)
            found.add(resource[1] if resource else auth and auth.get("server_id"))
        return found - {None}

    async def provider_rejected(
        self, name: str, run_id: str | None
    ) -> tuple[str, dict[str, Any]] | None:
        """The auth error result for a built-in OAuth tool's provider 401 (3-5), the same
        as an MCP 401's: the actor's own credential becomes ``auth_needed``, so a resumed
        run's check does not find it healthy and repeat the 401 (unless it changed after the
        run read it, such as by another run's refresh). ``None`` (the call fails
        as before) for a tool that is not guarded or not OAuth, or an unknown state."""
        from app.agent_runtime.mcp_auth_context import McpAuthContext, auth_error_result
        from app.agent_runtime.mcp_auth_errors import McpAuthError
        from app.credentials.connection_requirements import kind_for_definition

        tool = self.policy.guarded.get(name)
        if tool is None:
            return None
        try:
            state = (await self.policy.read_states([tool])).get(name)
        except Exception:
            logger.warning("connection state unavailable for tool %s", name, exc_info=True)
            return None
        if state is None or kind_for_definition(state.definition_key) != "oauth":
            return None
        mine = state.user_id is not None and state.user_id == self.policy.actor_user_id
        context = McpAuthContext(
            server_url="",
            server_name=tool.resource_name,
            server_id=tool.resource_id,
            credential_id=tool.credential_id,
            credential_mode=tool.credential_mode,
            fixable_by="me" if mine else "owner",
            connect_kind="oauth",
            granted_scope=None,
            conversation_id=None,
            run_source=None,
            tenant_id=tool.tenant_id,
            definition_key=state.definition_key,
            resource_type=tool.resource_type,
            credential_read_at=self.policy.prepared_at,
        )
        refused = McpAuthError("auth_required", 401, error_code="invalid_token", call_unsent=True)
        return await auth_error_result(refused, context, name, run_id=run_id)

    async def _still_broken(self, payload: dict[str, Any]) -> bool:
        ids = {str(i["credential_id"]) for i in payload["items"] if i.get("credential_id")}
        tools = [t for t in self.policy.guarded.values() if t.credential_id in ids]
        if not tools:
            return False
        try:
            states = await self.policy.read_states(tools)
        except Exception:
            return False
        current = [states.get(tool.name) for tool in tools]
        return any(state is not None and state.status != "active" for state in current)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        call = request.tool_call
        code = self.policy.denied.get(call["name"])
        if code is None and request.tool is None:
            code = "tool_not_allowed"
        check = self.policy.checks.get(call["name"])
        if code is None and check is not None:
            allowed = await check()
            code = (
                None
                if allowed
                else ("authz_unavailable" if allowed is None else "permission_required")
            )
        if code is not None:
            from app.chat_recovery.review_dispatch import refused_before_dispatch

            return refused_before_dispatch(refusal(call, code))
        return await handler(request)


def guard_wanted(cfg: Any, tools: Sequence[BaseTool], *, mode: GuardMode, card: bool) -> bool:
    """Whether a fresh run installs the guard.

    With the card flag on, every user-facing root run gets it so an in-run connection
    problem becomes a card in every authz mode (without a plan it only checks
    connections). Otherwise only while run types are enforced.
    """

    if card and mode == "interrupt":
        return True
    if cfg.access_plan is None:
        return False
    if runtime_access_enforced():
        return True
    from app.agent_runtime.room_news_connection import is_room_news_tool

    return mode == "interrupt" and any(is_room_news_tool(tool) for tool in tools)


async def pinned_guard(
    cfg: Any, tools: Sequence[BaseTool], *, mode: GuardMode, run_id: str | None = None
) -> bool:
    """``guard_wanted``, fixed on the run (``run_id``, or the fenced run) when it is first
    prepared.

    Recovery compares the middleware list, so a later generation of the same run keeps
    the first answer even after the flag changed. A resume run continues its parent's
    checkpoint, whose pending interrupt sits on a node the guard renames
    (``connection_guard_order``): it keeps the parent's guard, and the flag alone never
    adds one (authz enforcement still does, as before the flag). A run prepared before
    the pin existed keeps the flag-off rule. Only the root (``interrupt``) graph is pinned.
    """

    from app.credentials.connection_requirements import card_enabled

    def wanted(card: bool) -> bool:
        return guard_wanted(cfg, tools, mode=mode, card=card)

    if mode != "interrupt":
        return wanted(card_enabled())
    return await _pinned(cfg, run_id, GUARD_PIN_KEY, wanted)


async def pinned_subagent_guards(cfg: Any, run_id: str | None = None) -> bool:
    """Whether the subagents of a private chat run get the card's ``refuse`` guard, fixed
    on the run under its own key the way ``pinned_guard`` fixes the root's: the card flag
    at the first preparation, the stored answer on recovery, the parent run's answer on a
    resume, and the flag-off rule (no guard) for a run prepared before this pin existed."""

    return await _pinned(cfg, run_id, SUBAGENT_GUARD_PIN_KEY, lambda card: card)


async def _pinned(cfg: Any, run_id: str | None, key: str, wanted: Callable[[bool], bool]) -> bool:
    """``wanted(card)`` stored on the run (``run_id``, or the fenced run) under ``key``."""

    from sqlalchemy import select

    from app.chat_recovery.fence import current_run_fence, lock_run_fence, open_run_session
    from app.credentials.connection_requirements import card_enabled
    from app.database import async_session, tenant_session
    from app.models.conversation_run import ConversationRun

    async def pin(db: Any, run: ConversationRun, *, first: bool) -> bool:
        metadata = run.metadata_json or {}
        stored = metadata.get(key)
        if isinstance(stored, bool):
            return stored
        if run.source == "resume" and run.parent_run_id is not None:
            parent = await db.scalar(
                select(ConversationRun.metadata_json).where(
                    ConversationRun.id == run.parent_run_id,
                    ConversationRun.conversation_id == run.conversation_id,
                )
            )
            inherited = (parent or {}).get(key) is True
            installed = inherited or wanted(False)
        else:
            installed = wanted(card_enabled() and first)
        run.metadata_json = {**metadata, key: installed}
        await db.commit()
        return installed

    fence = current_run_fence()
    if fence is not None:
        async with open_run_session(fence) as db:
            return await pin(db, await lock_run_fence(db, fence), first=fence.generation == 1)
    run_uuid, conversation_id = _uuid(run_id), _uuid(getattr(cfg, "thread_id", None))
    if run_uuid is None or conversation_id is None:
        return wanted(card_enabled())
    try:
        async with tenant_session(cfg.org_context, maker=async_session) as db:
            run = await db.scalar(
                select(ConversationRun)
                .where(
                    ConversationRun.id == run_uuid,
                    ConversationRun.conversation_id == conversation_id,
                )
                .with_for_update()
            )
            return wanted(card_enabled()) if run is None else await pin(db, run, first=True)
    except Exception:
        logger.warning(
            "connection guard pin unavailable run_id=%s key=%s", run_id, key, exc_info=True
        )
        return wanted(False)


def _uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def with_connection_guard(
    middleware: list[Any],
    cfg: Any,
    tools: Sequence[BaseTool],
    *,
    mode: GuardMode,
    installed: bool | None = None,
) -> list[Any]:
    """``middleware`` plus the run's guard when ``installed`` (default: ``guard_wanted``).

    With the runtime flag the root (``interrupt``) guard also arms the run's credentialed
    registry tools, so their provider 401 asks for the connection (3-5).
    """

    if installed is None:
        from app.credentials.connection_requirements import card_enabled

        installed = guard_wanted(cfg, tools, mode=mode, card=card_enabled())
    if not installed:
        return middleware
    guard = ConnectionGuardMiddleware(build_connection_guard_policy(cfg, tools, mode=mode))
    if mode == "interrupt":
        _arm(guard, tools)
    return [*middleware, guard]


def _arm(guard: ConnectionGuardMiddleware, tools: Sequence[BaseTool]) -> None:
    """With the runtime flag, the guard's credentialed registry tools turn a provider 401
    into the auth error result (3-5) instead of failing."""

    from app.credentials.connection_requirements import runtime_enabled
    from app.tool_gateway.langchain import GatewayTool

    if not runtime_enabled():
        return
    for tool in tools:
        if (
            isinstance(tool, GatewayTool)
            and tool.descriptor.executor == "http"
            and tool.name in guard.policy.guarded
        ):
            tool.on_auth_rejection(guard.provider_rejected)


def hold_subagent_guard(spec: dict[str, Any], cfg: Any) -> None:
    """Keep the guard of a private chat run's subagent ``spec`` (built from ``cfg``) for
    ``place_subagent_guards``: the one the access plan installed, else a ``refuse`` guard
    for the card. The card's guard stays out of ``spec["middleware"]`` until the run's pin
    places it, so the child's recovery pin never depends on the flag."""

    installed = next(
        (m for m in spec.get("middleware", ()) if isinstance(m, ConnectionGuardMiddleware)),
        None,
    )
    spec[HELD_GUARD_KEY] = installed or ConnectionGuardMiddleware(
        build_connection_guard_policy(cfg, spec.get("tools") or (), mode="refuse")
    )


async def place_subagent_guards(cfg: Any, *, run_id: str | None) -> None:
    """Before the root graph is built: the held card guards join their subagents when
    ``pinned_subagent_guards`` says so, where the access plan's guard sits (before the
    spend check), so the subagents' connection problems reach the watching run in every
    authz mode. Like the root's, the guards arm their registry tools (provider 401)."""

    from app.agent_runtime.runtime.usage_guard import UsageLimitGuardMiddleware

    held = [
        (spec, spec.pop(HELD_GUARD_KEY))
        for spec in cfg.subagents_config or ()
        if HELD_GUARD_KEY in spec
    ]
    if not held:
        return
    card = await pinned_subagent_guards(cfg, run_id)
    for spec, guard in held:
        middleware = list(spec.get("middleware") or ())
        if not any(item is guard for item in middleware):
            if not card:
                continue
            at = next(
                (i for i, m in enumerate(middleware) if isinstance(m, UsageLimitGuardMiddleware)),
                len(middleware),
            )
            spec["middleware"] = [*middleware[:at], guard, *middleware[at:]]
        _arm(guard, spec.get("tools") or ())


__all__ = [
    "GUARD_NAME",
    "GUARD_PIN_KEY",
    "SUBAGENT_GUARD_PIN_KEY",
    "ConnectionGuardMiddleware",
    "guard_wanted",
    "hold_subagent_guard",
    "pinned_guard",
    "pinned_subagent_guards",
    "place_subagent_guards",
    "with_connection_guard",
]
