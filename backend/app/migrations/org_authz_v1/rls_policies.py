"""m92 (I-06): ``tenant_boundary`` policy expressions and the DDL that installs them.

Sessions set ``app.tenant_id``/``app.user_id`` with transaction-local
``set_config(..., true)`` (``app/database.py``); trusted infrastructure sets
``app.scope=platform``, trusted login gateways ``app.scope=identity``. Casts
always go through ``nullif(..., '')`` because a reused connection keeps an
empty string after the transaction ends (plan 8.8 rule 1).

Statement builders are pure (identifier quoting is injected) so unit tests can
check the generated SQL for every table without PostgreSQL.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Final, assert_never

from app.migrations.org_authz_v1.rls_children import CHILDREN, Parent
from app.migrations.org_authz_v1.rls_manifest import (
    ACCOUNTING_READ_TABLES,
    DIRECT_TENANT,
    GLOBAL_IDENTITY,
    GLOBAL_SELF,
    IDENTITY_DIRECTORY,
    PLATFORM_CATALOG,
    PLATFORM_ONLY,
    SEPARATE_READ_TABLES,
    SpecialTable,
)

POLICY: Final = "tenant_boundary"
AUTHZ_QUEUE: Final = "authz_outbox"
TENANT: Final = "nullif(current_setting('app.tenant_id', true), '')::uuid"
USER: Final = "nullif(current_setting('app.user_id', true), '')::uuid"
PLATFORM: Final = "current_setting('app.scope', true) = 'platform'"
IDENTITY: Final = "current_setting('app.scope', true) = 'identity'"

Quote = Callable[[str], str]


@dataclass(frozen=True, slots=True)
class TablePolicy:
    table: str
    read: str
    write: str


def parent_exists(quote: Quote, child: str, parent: Parent, *, catalog: bool = False) -> str:
    """Resolve ownership through an RLS-protected parent, never through FK trust."""
    local = f"{quote(child)}.{quote(parent.local_column)}"
    predicate = f"boundary_parent.id = {local}"
    if parent.table in DIRECT_TENANT and not parent.catalog_reference:
        allowed = f"boundary_parent.tenant_id = {TENANT}"
        if catalog:
            allowed = f"({allowed} OR boundary_parent.tenant_id IS NULL)"
        predicate += f" AND ({allowed})"
    result = f"EXISTS (SELECT 1 FROM {quote(parent.table)} AS boundary_parent WHERE {predicate})"  # noqa: S608
    return f"({local} IS NULL OR {result})" if parent.optional else result


def _scoped(read: str, write: str) -> tuple[str, str]:
    return (
        f"({PLATFORM}) OR ({TENANT} IS NOT NULL AND ({read}))",
        f"({PLATFORM}) OR ({TENANT} IS NOT NULL AND ({write}))",
    )


def _identity(name: str) -> TablePolicy:
    own = f"{'id' if name == 'users' else 'user_id'} = {USER}"
    if name == "users":
        own += (
            " OR EXISTS (SELECT 1 FROM tenant_members AS member "  # noqa: S608 - fixed SQL
            f"WHERE member.user_id = users.id AND member.tenant_id = {TENANT} "
            "AND member.status = 'active')"
        )
    trusted = f"({PLATFORM}) OR ({IDENTITY})"
    return TablePolicy(name, f"({trusted}) OR ({own})", trusted)


def _skill_usage(quote: Quote, name: str) -> str:
    """Own-company skill, or a platform catalog skill used from a company conversation/agent.

    A catalog skill row is only bound to a company through a non-null
    conversation or agent (each checked against the session company), so a
    platform skill's usage never becomes visible to every company.
    """
    optional = " AND ".join(
        parent_exists(quote, name, parent)
        for parent in (
            Parent("conversations", "conversation_id", optional=True),
            Parent("skill_evaluation_runs", "evaluation_run_id", optional=True),
            Parent("agents", "agent_id", optional=True),
        )
    )
    own = parent_exists(quote, name, Parent("skills", "skill_id"))
    catalog = (
        "EXISTS (SELECT 1 FROM skills AS boundary_parent WHERE boundary_parent.id = "  # noqa: S608
        f"{quote(name)}.skill_id AND boundary_parent.tenant_id IS NULL) AND "
        "(conversation_id IS NOT NULL OR agent_id IS NOT NULL)"
    )
    return f"({PLATFORM}) OR ({TENANT} IS NOT NULL AND (({own}) OR ({catalog})) AND {optional})"


def _special(quote: Quote, name: str) -> TablePolicy:
    match SpecialTable(name):
        case SpecialTable.SKILL_VERDICTS:
            visible = (
                "EXISTS (SELECT 1 FROM marketplace_versions v JOIN marketplace_items i "  # noqa: S608
                "ON v.item_id=i.id WHERE v.id=skill_catalog_verdicts.version_id "
                "AND i.is_system AND i.tenant_id IS NULL AND i.org_id IS NULL "
                "AND i.status='published' AND i.visibility='system')"
            )
            read, write = f"({PLATFORM}) OR ({TENANT} IS NOT NULL AND {visible})", PLATFORM
        case SpecialTable.TENANTS:
            read, write = _scoped(f"id = {TENANT}", f"id = {TENANT}")
        case SpecialTable.TEMPLATES | SpecialTable.SKILL_PROFILES:
            read, write = f"({PLATFORM}) OR ({TENANT} IS NOT NULL)", PLATFORM
        case SpecialTable.HEALTH_HISTORY:
            kinds = (("model", "models"), ("mcp_server", "mcp_servers"))

            def allowed(*, catalog: bool) -> str:
                return " OR ".join(
                    f"(target_kind = '{kind}' AND "
                    f"{parent_exists(quote, name, Parent(table, 'target_id'), catalog=catalog)})"
                    for kind, table in kinds
                )

            read, write = _scoped(allowed(catalog=True), allowed(catalog=False))
        case SpecialTable.SKILL_USAGE:
            read = write = _skill_usage(quote, name)
        case unreachable:
            assert_never(unreachable)
    return TablePolicy(name, read, write)


def legacy_oauth_policy(quote: Quote) -> TablePolicy:
    name = "credential_oauth_states"
    owner = parent_exists(quote, name, Parent("credentials", "credential_id"))
    return TablePolicy(name, *_scoped(owner, owner))


def table_policy(quote: Quote, name: str) -> TablePolicy:
    policy = _table_policy(quote, name)
    if name not in IDENTITY_DIRECTORY:
        return policy
    gateway = f"({IDENTITY}) OR "
    return TablePolicy(name, gateway + f"({policy.read})", gateway + f"({policy.write})")


def _goal_policy(quote: Quote, name: str) -> TablePolicy:
    """Reject links to another private conversation even within the same tenant."""
    row = quote(name)
    if name == "conversation_goals":
        belongs = (
            "EXISTS (SELECT 1 FROM conversations AS c "  # noqa: S608
            f"WHERE c.id = {row}.conversation_id AND c.tenant_id = {TENANT} "
            f"AND c.tenant_id = {row}.tenant_id AND c.org_id = {row}.org_id "
            f"AND c.user_id = {row}.user_id)"
        )
    else:
        input_check = ""
        if name == "goal_attempts":
            input_check = (
                f" AND ({row}.followup_input_id IS NULL OR EXISTS "  # noqa: S608
                "(SELECT 1 FROM conversation_run_inputs AS i "
                f"WHERE i.id = {row}.followup_input_id AND i.conversation_id = g.conversation_id "
                "AND i.user_id = g.user_id))"
            )
        belongs = (
            "EXISTS (SELECT 1 FROM conversation_goals AS g JOIN conversation_runs AS r "  # noqa: S608
            f"ON r.id = {row}.run_id WHERE g.id = {row}.goal_id AND g.tenant_id = {TENANT} "
            "AND r.tenant_id = g.tenant_id AND r.org_id = g.org_id "
            "AND r.user_id = g.user_id AND r.conversation_id = g.conversation_id"
            f"{input_check})"
        )
    return TablePolicy(name, *_scoped(belongs, belongs))


def _independent_job_policy(quote: Quote, name: str) -> TablePolicy:
    job = quote(name)
    bindings = [f"{job}.tenant_id = {TENANT}"]
    for side in ("parent", "child"):
        bindings.append(
            f"EXISTS (SELECT 1 FROM {quote('conversation_runs')} AS r "  # noqa: S608
            f"WHERE r.id = {job}.{side}_run_id "
            f"AND r.conversation_id = {job}.{side}_conversation_id "
            f"AND r.tenant_id = {job}.tenant_id AND r.org_id = {job}.org_id "
            f"AND r.user_id = {job}.user_id)"
        )
    bindings.append(
        f"({job}.pending_approval_run_id IS NULL OR EXISTS ("  # noqa: S608
        f"SELECT 1 FROM {quote('conversation_runs')} AS r "
        f"WHERE r.id = {job}.pending_approval_run_id "
        f"AND r.conversation_id = {job}.child_conversation_id "
        f"AND r.tenant_id = {job}.tenant_id AND r.org_id = {job}.org_id "
        f"AND r.user_id = {job}.user_id))"
    )
    bound = " AND ".join(bindings)
    return TablePolicy(name, *_scoped(bound, bound))


_EVALUATION_PARENTS: Final = {
    "skill_evaluation_trials": (
        "EXISTS (SELECT 1 FROM skill_evaluation_runs AS r "
        "JOIN skill_evaluation_sets AS es ON es.id = r.evaluation_set_id "
        "AND es.skill_id = r.skill_id AND es.user_id = r.user_id "
        "JOIN skills AS s ON s.id = r.skill_id AND s.user_id = r.user_id "
        "WHERE r.id = skill_evaluation_trials.run_id AND r.kind = 'agent' "
        "AND r.user_id = skill_evaluation_trials.user_id "
        "AND s.tenant_id = skill_evaluation_trials.tenant_id "
        "AND s.org_id = skill_evaluation_trials.org_id AND NOT s.is_system)"
    ),
    "skill_evaluation_cleanups": (
        "EXISTS (SELECT 1 FROM skill_evaluation_trials AS t "
        "WHERE t.id = skill_evaluation_cleanups.trial_id "
        "AND t.run_id = skill_evaluation_cleanups.run_id "
        "AND t.tenant_id = skill_evaluation_cleanups.tenant_id "
        "AND t.org_id = skill_evaluation_cleanups.org_id "
        "AND t.user_id = skill_evaluation_cleanups.user_id)"
    ),
}


def _evaluation_policy(quote: Quote, name: str) -> TablePolicy:
    parent = _EVALUATION_PARENTS[name]
    row = quote(name)
    org = "nullif(current_setting('app.org_id', true), '')::uuid"
    owner = (
        "nullif(current_setting('app.scope', true), '') IS NULL "
        f"AND {row}.tenant_id = {TENANT} AND {row}.org_id = {org} AND {row}.user_id = {USER}"
    )
    predicate = f"{owner} AND {parent}"
    return TablePolicy(name, predicate, predicate)


def _table_policy(quote: Quote, name: str) -> TablePolicy:
    if name in _EVALUATION_PARENTS:
        return _evaluation_policy(quote, name)
    if name in {"conversation_goals", "goal_attempts", "goal_transition_intents"}:
        return _goal_policy(quote, name)
    if name == "independent_chat_jobs":
        return _independent_job_policy(quote, name)
    from .rls_manifest import SKILL_PLAN_TABLES

    if (name.startswith("moldy_") or name == "web_change_receipts") and name in DIRECT_TENANT:
        org = "nullif(current_setting('app.org_id', true), '')::uuid"
        owner = f"tenant_id = {TENANT} AND org_id = {org} AND user_id = {USER}"
        return TablePolicy(name, *_scoped(owner, owner))
    if name in SKILL_PLAN_TABLES:
        org = "nullif(current_setting('app.org_id', true), '')::uuid"
        own = f"tenant_id = {TENANT} AND org_id = {org}"
        return TablePolicy(name, *_scoped(own, own))
    if (name.startswith("team_") and name in DIRECT_TENANT) or name in {
        "skill_intakes",
        "skill_inspections",
        "skill_installations",
        "installation_plans",
        "installation_dependencies",
        "skill_tool_requirements",
        "tool_request_plans",
        "research_runs",
        "research_attempts",
    }:
        org = "nullif(current_setting('app.org_id', true), '')::uuid"
        boundary = f"tenant_id = {TENANT} AND org_id = {org}"
        return TablePolicy(name, *_scoped(boundary, boundary))
    if name.startswith("execution_") and name in DIRECT_TENANT:
        company = f"tenant_id = {TENANT}"
        accounting = "current_setting('app.execution_accounting', true) = 'on'"
        if name in {"execution_budget_periods", "execution_company_charges"}:
            boundary = f"{company} AND {accounting}"
            return TablePolicy(name, *_scoped(boundary, boundary))
        org = "nullif(current_setting('app.org_id', true), '')::uuid"
        write = f"{company} AND (org_id = {org} OR (scope_kind = 'tenant' AND {accounting}))"
        read = write
        if name in ACCOUNTING_READ_TABLES:
            read = f"({write}) OR ({company} AND {accounting})"
        return TablePolicy(name, *_scoped(read, write))
    if name in DIRECT_TENANT:
        write = f"tenant_id = {TENANT}"
        read = f"({write} OR tenant_id IS NULL)" if name in PLATFORM_CATALOG else write
        return TablePolicy(name, *_scoped(read, write))
    if name == AUTHZ_QUEUE:
        return TablePolicy(
            name, PLATFORM, f"({PLATFORM}) OR ({IDENTITY}) OR ({TENANT} IS NOT NULL)"
        )
    if name in PLATFORM_ONLY:
        return TablePolicy(name, PLATFORM, PLATFORM)
    if name in GLOBAL_IDENTITY:
        return _identity(name)
    if name in GLOBAL_SELF:
        own = f"({PLATFORM}) OR (user_id = {USER})"
        return TablePolicy(name, own, own)
    if name in CHILDREN:
        rule = CHILDREN[name]
        read = " AND ".join(
            parent_exists(quote, name, parent, catalog=rule.catalog_read) for parent in rule.parents
        )
        write = " AND ".join(parent_exists(quote, name, parent) for parent in rule.parents)
        return TablePolicy(name, *_scoped(read, write))
    return _special(quote, name)


def create_policy_sql(quote: Quote, policy: TablePolicy) -> tuple[str, ...]:
    table = quote(policy.table)
    if policy.table in SEPARATE_READ_TABLES:
        return (
            f"DROP POLICY IF EXISTS {POLICY}_read ON {table}",
            f"DROP POLICY IF EXISTS {POLICY} ON {table}",
            f"CREATE POLICY {POLICY} ON {table} FOR ALL "
            f"USING ({policy.write}) WITH CHECK ({policy.write})",
            f"CREATE POLICY {POLICY}_read ON {table} FOR SELECT USING ({policy.read})",
        )
    return (
        f"DROP POLICY IF EXISTS {POLICY} ON {table}",
        f"CREATE POLICY {POLICY} ON {table} AS PERMISSIVE FOR ALL "
        f"USING ({policy.read}) WITH CHECK ({policy.write})",
    )


def enable_sql(quote: Quote, tables: Iterable[str]) -> tuple[str, ...]:
    return tuple(
        statement
        for name in tables
        for statement in (
            f"ALTER TABLE {quote(name)} ENABLE ROW LEVEL SECURITY",
            f"ALTER TABLE {quote(name)} FORCE ROW LEVEL SECURITY",
        )
    )


def disable_sql(quote: Quote, tables: Iterable[str]) -> tuple[str, ...]:
    return tuple(
        statement
        for name in tables
        for statement in (
            f"ALTER TABLE {quote(name)} NO FORCE ROW LEVEL SECURITY",
            f"ALTER TABLE {quote(name)} DISABLE ROW LEVEL SECURITY",
        )
    )


def drop_policy_sql(quote: Quote, tables: Iterable[str]) -> tuple[str, ...]:
    return tuple(
        f"DROP POLICY IF EXISTS {policy} ON {quote(name)}"
        for name in tables
        for policy in (
            (POLICY, f"{POLICY}_read")
            if name.startswith("execution_") or name in SEPARATE_READ_TABLES
            else (POLICY,)
        )
    )


def grant_app_role_sql(quote: Quote, role: str) -> tuple[str, ...]:
    """DML only: the app role never owns, alters or creates Moldy tables."""
    target = quote(role)
    return (
        f"GRANT USAGE ON SCHEMA public TO {target}",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {target}",
        f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {target}",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {target}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO {target}",
    )
