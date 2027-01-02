# ADR-023: Tenant, organization, authorization and sharing

Date: 2026-10-10
Status: Accepted for implementation; production enforcement pending evidence
Plan-Task: A-01

## Context

The implementation baseline is `9657ca60552e8f5e8c45ce6a8bd176c500c8992a`.
Existing JWT authentication establishes an active user, while services authorize
primarily by ownership and the platform operator flag. Conversations inherit
ownership from agents. There is no company or organization boundary. Sharing
therefore requires changes to persistence, runtime credential resolution,
background work, public links, UI state and authorization, together.

The user authorized the complete implementation in
[the supplied plan](../exec-plans/active/org-authz-plan.html), including its chapter 19
decisions. The original HTML is preserved. Deviations and verification evidence
are recorded in [the execution record](../exec-plans/active/org-authz-progress.md).

## Decisions

1. **D1–D4:** OpenFGA server 1.22.0, Python SDK 0.10.5, one store per instance.
   PostgreSQL owns relationships; OpenFGA is a rebuildable projection. Each
   organization belongs to one tenant and each shared resource to one
   organization. The application rejects cross-organization grants before writes.
2. **D5–D7:** Private data uses user and organization filters outside OpenFGA.
   The application checks action permissions, not owner/editor roles. Common
   sharing levels are consumer, viewer, editor, manager, owner; credentials
   expose consumer, manager and owner only.
3. **D8–D9:** Administrators govern resources without implicit content access.
   Platform operators cannot read tenant content. Single-tenant migration also
   grants the existing operator tenant and default-organization administration.
4. **D10–D13:** Current organization is a server-set HttpOnly cookie with
   membership verified on every request. Rollout is legacy, shadow, enforce,
   optionally by type. Additions commit DB and outbox before FGA writes.
   Revocations commit a denial marker first, then delete FGA tuples, then
   finalize. Lists combine DB candidates and batches of 50 checks.
5. **D14–D18:** Resource attachments record the delegating user and source link.
   Loss of the delegator's rights breaks the attachment. Credentials have
   none/shared/per_user modes; personal accounts cannot be shared by default.
   Credential-bearing delegation requires can_share. Authentication interrupts
   use the existing durable HITL path, with server validation of resume choices.
   Credential destinations are restricted by allowed hosts, including redirects.
6. **D19–D20:** Agent deletion archives the agent, immediately stopping execution,
   sharing and schedules. Permanent deletion preserves private conversations as
   read-only records with agent-name snapshots. All 13 runtime construction paths
   pass through prepare_authorized_runtime.
7. **D21–D25:** Tenant is the company boundary, organization the sharing boundary.
   Deployment mode is single_tenant or multi_tenant. Platform, tenant and
   organization settings only narrow permission. Transaction-scoped tenant RLS
   provides defense in depth. Limits apply simultaneously to company,
   organization, user and agent.

## Confirmed product choices (chapter 19)

- Users may belong to multiple organizations and tenants. Upgraded users are
  builders; newly registered users are members. Auditors need no content access.
- Personal account definitions are google_workspace_oauth2, srt_account,
  ktx_account, foresttrip_account and, by default, mcp_oauth2.
- Runtime memory is user plus user×agent; shared operational memory is edited
  only from settings by editors. Other users submit proposals.
- Removed-member retention defaults to 30 days (7–3650); agent trash to 30 days
  (7–90); conversation retention is unlimited by default (30–3650 when set).
- Marketplace defaults to organization visibility. Tenant publication policy is
  disabled/open/approval, default approval. Installations are credential-free copies.
- Each tenant has envelope-encrypted data keys; old ciphertext stays readable
  during migration. Tenant audit retention defaults to 365 days (90–3650).
- This scope includes verified domains, tested per-tenant OIDC and LDAP/AD,
  required SSO, emergency administrators, JIT and IdP-group role mappings.
  SAML uses optional Keycloak mediation.
- Agent runtime identity and delegated human identity are recorded separately.
- Follow-ups remain outside scope: email delivery, self-service company signup,
  compliance conversation access, direct SAML, SCIM, customer-managed keys,
  external agent identities/token exchange, billing and organization-crossing sharing.

## Rollout and acceptance

PR 1 preserves AUTHZ_MODE=legacy and DB_RLS_ENABLED=false. It includes P0–P7
and P8 implementation tasks. Production shadow observation requires 14
consecutive days of zero differences with real requests. Enforcement then
stabilizes for two weeks before PR 2 removes legacy code and destructive columns.
These elapsed-time operational gates cannot be replaced by synthetic tests.
User study U-05 requires real internal participants; automated browser checks
are separate evidence.

Every task has an atomic commit, tests and explicit acceptance status. New routes
must declare a policy. Cookie mutations retain CSRF. Hidden resources respond
404; a visible resource with insufficient action permission responds 403.
Enforced FGA errors deny with 503, while private reads remain independent.

## Decision clarifications

- A-13's [event and schema crosswalk](../org-authz/org-authz-event-contract.md)
  records all 19 original event rows, their concrete DB/tuple/revocation sources,
  and explicit R1–R8 resolutions where the original sections conflict. The
  crosswalk is a reviewed schema contract; event execution and exact emitted
  tuple-set tests remain requirements of the later service/runtime tasks.
- m82 records its original and completed modified values in the reserved,
  server-managed `tenants.settings._migration_m82` entry. Rollback verifies the
  complete snapshot and dependency inventory before writes; new rows, changed
  ownership/scope or missing provenance require explicit reconciliation. It
  never clears ownership from post-upgrade conversations. Subsequent tenant
  settings APIs must reject client changes to reserved keys and preserve them
  during settings updates. The snapshot excludes credential ciphertext/password
  fields, is not an authorization receipt, and must not be exposed through the
  product settings response.
  Snapshot version 2 also records actual incoming-FK dependency closure and
  optional saver identity/reference keys. New or reparented indirect rows must
  fail preflight before parent ownership or scope is restored; payload and
  credential secret fields are excluded. Missing version-2 provenance requires
  reconciliation. PostgreSQL locks keep verification and restoration in one
  writer-stable transaction; the concurrency regression uses a real second
  connection during that window.
- Deferred m92 explicitly classifies every physical table, including indirect
  child/history rows and the four LangGraph saver tables. Unknown tables stop
  activation before policy DDL. Parent EXISTS policies protect child rows and
  secondary references; foreign keys alone do not propagate RLS. Global identity
  gateways use a trusted internal identity context. Outbox, migration history
  and saver tables use a trusted internal platform service context; neither
  context may come from HTTP input or `is_super_user`. Tenant sessions cannot
  read saver payloads. The future saver pool must enter its service context only
  after conversation/runtime authorization. This strengthens the plan's
  checkpointer exception; it does not enable RLS in the current app.
- A-13 makes `user_identities.connection_id` nullable with `ON DELETE SET NULL`.
  It records the connection that first established the global identity, rather
  than owning that identity. Every login must independently validate its current
  active tenant connection, verified issuer, subject and tenant membership; it
  must never authorize through the historical connection pointer. Removing or
  disabling tenant A's connection cannot affect tenant B's mapping for the same
  OIDC issuer and subject. LDAP issuers are namespaced by connection ID because
  directory subject identifiers are connection-local. This retains the plan's
  22 tables and global unique issuer/subject contract without tenant-owned global
  identity lifecycle. H-08 must test current-connection acceptance end to end.
- LDAP settings have explicit encrypted bind-password, key ID, server/TLS,
  user/group base DN and filters, attribute mapping and CA certificate columns.
  Draft connections may be incomplete; tested/active LDAP connections require
  their mandatory settings. The database rejects plaintext LDAP URLs; runtime
  H-08 still must validate certificates, perform StartTLS before credentials and
  suppress credential logging.
- A-13 mentions 19 new tables, while sections 6.1 and 20.1 specify 22 including
  three SSO tables. The canonical schema scope is all 22 tables, not 19.
- Section 18 suggests a separate D-01 PR, conflicting with the detailed two-PR
  delivery in 17.4. Follow 17.4: D-01 remains an independently reviewable commit
  inside PR 1.
- Reserved knowledge/database/workflow types remain model-only until their
  features exist. No placeholder product endpoints are added for them.
- A-08 uses a syntax-aware inventory of 173 occurrences in 65 files, verified
  against the exact baseline commit. Appendix A's restricted regex omits 19
  occurrences in eight files and undercounts 10 occurrences in listed files.
  The stronger ratchet pins expressions and occurrence counts per file, so
  deleting one old predicate cannot excuse adding a different one. Historical
  HTML totals remain unchanged.
- A-07 initially attaches policies from frozen, explicit route identities at app
  registration instead of editing 49 existing route modules solely for markers.
  Unknown routes receive no default and fail the meta test. P3 declarations take
  precedence; this reduces unrelated route churn while preserving the gate.
- A-09 pins CSRF presence during the legacy phase. The claimed existing
  ownership-before-CSRF order is false: E2E helpers explicitly put ownership
  after CSRF. The stricter target order will be introduced and behavior-tested
  with resource policies in P3; legacy response precedence remains unchanged.
- A-10 confirms that LangChain after-model hooks run in reverse middleware
  order. P5 must assemble `[approval, connection_guard]` with `interrupt_on=None`
  explicitly, so the guard node executes before the approval node. Combining
  both interrupts inside one hook is unsafe: after connection state changes,
  the approval interrupt can consume the earlier authentication resume value.
  Keep separate checkpoint nodes and use the native HITL `when` predicate to
  exclude tool calls already resolved by permission-denial ToolMessages. Cancel
  must resolve outstanding call IDs before ending the graph. This narrows the
  existing ADR-012 top-level injection rule for the authorized runtime path.
- A-05 requires the model-version schema introduced by m84 in P2. P0 tests use
  its explicit Core table contract in owned disposable schemas, including real
  PostgreSQL. The CLI never creates tables or migrates an installation. Actual
  installation bootstrap therefore follows m84; P0 validates the command first.
  `MIGRATION_DATABASE_URL` is mandatory for bootstrap, and read commands require
  explicit immutable store/model IDs rather than silently using the latest model.
- A-13 keeps drafts outside the live Alembic versions until their task stage is
  approved. The active head remains m77 during P0; schema review uses a separate
  declarative metadata rather than registering unfinished models in the app.
  All 22 new definitions are present, including the SSO trio that section 6.3
  omitted. Their creation is included in m80, before scope/backfill work.
- The chain is m78–m89, then m92, m90, m91. Consecutive numeric ordering would
  require PR2's legacy deletion before PR1/I-06 RLS and the enforcement
  stabilization period. Preserve revision IDs but correct dependencies; keep
  m92 operationally deferred and m90/m91 on PR2. No automatic `upgrade head`
  crosses deferred activation. Deferred drafts require observation/backup
  receipts; the explicit disposable-validation option is test evidence only.
- Physical clean-m77 PostgreSQL contains five additional historical tables:
  `_m11_dedup_connection_snapshot`, `_m11_dedup_tool_remap`,
  `_m11_tool_backfill_provenance`, `_m9_migrated_connections`, and
  `agent_creation_sessions`. None is read by app code. They retain old migration
  provenance/compatibility data and are preserved. Report 63 active ORM tables
  separately from 68 physical business/history tables; at m89 these become
  85 active and 90 physical, excluding Alembic and runtime-managed saver tables.
  Deferred RLS restricts the historical tables and global projection tables to
  explicit platform scope, rather than exposing them in tenant sessions.
- Existing FK/unique names differ between ORM create_all and migrated
  PostgreSQL. Drafts discover and replace the exact source constraint by its
  columns and fail on ambiguity. Rollback refuses preserved orphan histories or
  spend keys that cannot be collapsed without losing data.
- B-03 follows section 16.6 for explicit invalid organization cookies: deny with
  403 rather than silently selecting another organization. Section 8.1's
  illustrative fallback applies only to a stale saved preference when the
  cookie is absent. Both company and organization membership must be active,
  including for platform operators. Keep `OrgContext` separate from
  `CurrentUser`; no organization/authority claim is added to JWT. Read membership
  from DB on every request until a mutation-aware process cache exists; such a
  cache must preserve immediate removal/suspension behavior. Self organization
  listing/switching is not resource permission enforcement.

## B11/B12 company administration (candidate - verification pending)

This section records the design of the B11 company administration API and the
B12 SaaS operator API as implemented on `feature/org-authz` after the B08
baseline `c5cea625ee1e1470e386525edf120b02178bdbaf`. It describes a candidate.
The aggregate gate (parent Task 16), the F1–F6 reviews and the native
PostgreSQL lanes have not run, so nothing here records adoption of B11 or B12.
The route-by-route contract and the 9.7 ownership crosswalk are in
[the company administration contract](../org-authz/org-authz-company-administration-contract.md).
The candidate state is in [the execution record](../exec-plans/active/org-authz-progress.md).

### Schema: a dedicated company invitation table

- Migration `b11_company_administration` has exactly one parent,
  `b08_agent_lifecycle`. It adds `tenant_invitations`,
  `organizations.archived_at` and the `conversation_runs` materialization
  pair. It does not reuse `org_invitations` with a nullable `org_id`, for three
  reasons. First, a company administrator need not belong to any organization.
  Second, a nullable scope would weaken the organization FK and pending-row
  invariants that every B05 organization-invitation consumer relies on, and
  each of those consumers would need a null branch. Third, a company invitation
  grants no organization membership, so its acceptance rules differ.
- `tenant_invitations` stores a normalized (`lower(trim())`) email, a role of
  NULL, `admin` or `auditor`, a status of `pending`, `accepted` or `revoked`
  (a check constraint enforces the matching timestamp state), a unique token
  hash of exactly 64 lowercase hex digits, `expires_at > created_at`,
  actor/timestamp pairs, and a partial index on pending
  `(tenant_id, email, role)`.
- A check constraint ties `organizations.archived_at` to
  `status = 'archived'`. The migration backfills legacy archived rows from
  `updated_at`.
- `conversation_runs.runtime_materialized_at` and
  `runtime_materialization_sha256` are both set or both NULL, and the digest is
  64-hex. Together they are the durable cross-process marker of a prepared run.

### Token purpose and redaction

- A company token has the form `tv1.<invitation id hex>.<HMAC-SHA256>`. The
  MAC key is the JWT secret and the message is
  `"moldy/tenant-invitation/v1\0" || invitation_id.bytes`. Because the purpose
  string is separate from organization invitation tokens, one token cannot be
  replayed as the other. `POST /api/invitations/accept` and
  `POST /api/auth/register` select the company path by the `tv1.` prefix and
  use the B05 organization path otherwise.
- Only the SHA-256 of the token is stored. Tokens last seven days and can be
  used once. Because the plaintext can be rebuilt from the row ID, an
  idempotent create retry can return the same link. If the JWT secret has been
  rotated, the rebuilt token no longer matches the stored hash, and the
  response carries `token: null` until someone resends the invitation. Resend
  revokes the original and any same-content pending rows, then creates a
  replacement row with a new ID, so the token is new too.
- The plaintext link appears only in the create and resend responses and in
  the B12 company-creation response (for the first administrator). Lists,
  revocations and every other view omit both the token and its hash. Member
  views expose only a safe company identity and status. Auditor views expose
  counts and organization `name`/`member_count`. Administrator views add
  management metadata. Every view omits the secrets namespace, raw settings,
  key material, catalog, usage, audit and content IDs.

### If-Match

The Tenant ETag is the quoted ISO-8601 UTC value of `tenants.updated_at`. Each
mutation advances that value by at least 1 µs, so two writes in the same clock
tick still get different ETags. The Organization ETag is the quoted ISO-8601
UTC value of `organizations.updated_at`. A missing, malformed or stale value
returns `409 stale_version`.

| ETag | Routes |
| --- | --- |
| Tenant | B11 `PATCH /api/tenants/{tenant_id}`; members POST, PATCH and DELETE; `PUT .../roles/{user_id}`; invitations POST, resend and DELETE. B12 `PATCH /api/admin/tenants/{tenant_id}`, suspend and resume |
| Organization | `PATCH .../organizations/{org_id}` (rename), archive, restore |
| None | `POST .../organizations` (create), `POST /api/invitations/accept`, `POST /api/auth/register`, B12 `POST /api/admin/tenants` |

Precedence follows the contract. Invitation create checks ETag syntax first.
A same-content pending retry then returns `200` before the staleness
comparison, so a retry that sends a well-formed but stale ETag still gets the
idempotent result. Archiving a default organization returns `409` before the
ETag check. Suspend and resume take the Tenant lock, then check If-Match, then
treat a repeat of the current state as a no-op that changes neither the
version nor the audit log.

### Membership lock order and default registration

- Every membership-derived write and every invitation acceptance follows the
  same order. It first locks `Tenant` by primary key, sorting several tenants
  by UUID bytes. It then locks every affected existing `Organization` in
  ascending UUID-byte order. Only then does it lock the child rows
  (invitation, `TenantMember`, `OrganizationMember`, role, group and
  capability rows, envelopes) in stable table/key order. Under those locks it
  checks authority, target eligibility, membership state and preconditions
  again. Router and dependency reads, and invitation hash hints, are
  non-authoritative. No path locks an Organization before its Tenant
  (`app/authz/tenant_org_write_locks.py`).
- Public default registration is fixed to the bootstrap install company
  `DEFAULT_COMPANY_ID = uuid5(NAMESPACE_URL, "moldy/default-tenant")` and its
  `is_default` organization. A `default` organization that an operator creates
  for a new company is never a public default-registration target.
  Company-token registration creates only a tenant membership with an
  optional role. It enrols in no organization and sets neither
  `last_active_org_id` nor the active-organization cookie. When
  `allow_first_user_as_admin` is set, it also locks the fixed default Tenant,
  in sorted order, to serialize the first-user check.
- Default-organization archive policy (Policy A): no default organization can
  be archived. That includes a legacy default that is already archived. Once
  authority and the locks have been resolved without revealing whether the
  organization exists, a locked `is_default` row returns
  `409 default_organization_archive_forbidden`. This happens before the
  stale-version, confirmation-name and last-organization checks, and changes
  neither state nor the audit log. B11 never reassigns or clears `is_default`.
  Policy A narrows the canonical plan, which only forbids archiving the last
  organization (9.7 row at `org-authz-plan.html:1217`, S05 at line 1989). The
  narrowing is a decision of the parent plan
  (`.omo/plans/p1-company-administration.md:13`), not a chapter 19 decision of
  the HTML plan. Because the first organization of an operator-created company
  is its default organization, that organization can never be archived.

### Organization administrators, roles and exit

- `OrganizationCreate.administrator` may name an active tenant member, or an
  email that receives an organization invitation. After creation,
  administrators are managed only through the existing B04 routes
  `POST /api/orgs/{org_id}/members` and `PUT /api/orgs/{org_id}/roles`, which
  keep the Organization ETag and the last-administrator guard. B11 adds no
  duplicate administrator route.
- `PUT /api/tenants/{tenant_id}/roles/{user_id}` replaces the whole set of
  tenant roles. `{"roles": []}` is valid and leaves an active plain member. The
  final active company administrator cannot be role-cleared, suspended or
  removed. A tenant role never grants organization or content access.
- Exit seam: organization removal is split into the transaction-neutral
  functions `preflight_member_exit` and `apply_member_exit`. Company removal
  locks the Tenant and every affected Organization, preflights every
  membership, and then, in one caller transaction, applies the per-organization
  effects, the tenant-role deletion and `TenantMember.status = removed`.
  Covered owned resources abort with `409 resource_transfer_required`. Nothing
  is transferred automatically. E02 (transfer) and C04 (grant outbox) are the
  registered extension owners of this seam.

### Identifiers

- Tenant slug: supplied by the operator, globally unique (`uq_tenants_slug`),
  lowercase ASCII alphanumerics and hyphens, 3–40 characters, starting and
  ending with an alphanumeric. The secrets namespace is
  `tenants/{tenant_id}` (unique) and is never derived from the slug.
- Organization slug: derived on the server from the name by `slugify` (falling
  back to `org`), cut to 120 characters, and made unique within the tenant by
  `-2`, `-3`, … suffixes. Renaming keeps the slug. Names need not be unique.
  The first organization of an operator-created company has the slug
  `default`. The two algorithms are separate on purpose: a tenant slug is an
  external identifier, while an organization slug is tenant-local.

### Prepared runs and archive

- `PreparedRunLease` (`app/agent_runtime/runtime_config.py`) belongs to one
  process. It holds the compiled root and child runtimes, converted messages,
  the LangGraph config, the lease-bound checkpointer and seed, immutable
  snapshots, tool access classes and resolved secret values. Pickling or
  copying it raises an error. Only its non-secret digest is persisted, together
  with `runtime_materialized_at` and the `queued -> running` transition, while
  the materialization locks are held. The process-local registry moves a lease
  through `reserved -> pending_commit -> active [-> dispatching] ->
  terminalizing -> removed` and retires removed run IDs, so a lost lease is
  never rebuilt.
- After the marker, the access contract is closed:
  - The checkpoint saver reads only the frozen seed and the checkpoints this
    lease wrote under the exact thread, namespace and `moldy_run_id`. Any
    other access fails with `checkpoint_lineage_denied`.
  - Every tool belongs to exactly one class: `snapshot_safe`,
    `resolved_external`, `run_output` or `live_application_resource`.
    Classification is closed, nothing defaults to `snapshot_safe`, and live
    resources are limited to IDs preloaded into the lease.
  - The snapshot backend serves sealed snapshot paths and writes only below
    run-owned roots, which are kept separate from the shared data root.
  - Preparation, MCP discovery, credential resolution, memory loading, global
    checkpoint access and initial history loading all fail with
    `post_marker_hydration_denied`.
- Every execution entry (chat, queue/worker, Agent API, trigger, subagent)
  goes through `organization_execution_gateway`. The gateway locks
  `Tenant -> Organization -> owner TenantMember -> owner OrganizationMember ->
  User (KEY SHARE) -> sorted Agent lifecycle -> sorted Conversation` and
  requires an active Tenant, both owner memberships active, and an active user.
  An archived Organization is admitted only for the exact live lease. The
  gateway runs whether or not the lease flag is set, so legacy runs now also
  fail closed on suspension, owner-membership loss or archive.
- The lock order that covers all entries and organization archive is
  `Tenant, Organization, TenantMember, OrganizationMember, User, Agent
  lifecycle, AgentTrigger, AgentDeployment, Conversation, Run, Input,
  Envelope, Queue` (`ExecutionLockCursor` admits only ascending positions).
  Agent locks come before Trigger and Deployment locks, which matches the
  source order of the standalone B08 agent archive, restore and purge
  (`Agent lifecycle -> Agent -> AgentTrigger -> AgentDeployment`). Those B08
  paths take no parent row after Agent. The archive takes the Organization
  row `FOR UPDATE` before the Agent lifecycle lock, because it revokes the
  removed subagent links' delegations; taking it during the revoke inverted
  the order and deadlocked with queue recovery. A trigger claim enters the gateway and
  the Agent tree before it locks the trigger.
- Terminal states. Organization archive, and the reusable `tenant_suspended`
  writer seam, apply one projection to rows that are already locked:
  - an unclaimed pending input becomes `canceled`, keeps `run_id = NULL`, and
    its revision increases by 1;
  - a claimed input stays bound and becomes `failed`;
  - a run without the materialization pair becomes `failed`, inactive, with
    `completed_at` set and the exact `error_code`/`error_message`;
  - a linked API run becomes `failed` with `finished_at`, the same code and its
    link kept;
  - a linked trigger run becomes `failed` with `error_message = reason`;
  - live API and trigger envelopes that never linked to a run fail with the
    same code.

  Active triggers are paused (`next_run_at` cleared) and active deployments
  are disabled. Agent rows are never archived. A run that carries the
  materialization pair is left to finish through the closed contract. If its
  lease is lost, every dispatch fails with `prepared_run_lease_missing` and
  recovery terminalizes it (`running` becomes `failed`, `canceling` becomes
  `canceled`) without reading the agent or config and without rebuilding.
  Recovery under a denied gateway uses narrow terminal-only locks. A single
  table (`app/agent_runtime/run_error_codes.py`) maps errors to run codes:
  `tenant_suspended`, `forbidden`, `organization_archived`,
  `prepared_run_lease_missing` and `prepared_run_start_failed`. Nothing is
  retried or replayed automatically. Unpaired runs remain in ordinary queue
  recovery, which may prepare them again.
- Restore changes metadata only. It requires an archived row less than 30 days
  old (`organization_restore_expired` once the window has passed,
  `organization_unavailable` if the row is not archived), and it clears only
  the status and `archived_at`. It never changes `is_default`, re-enables a
  trigger or deployment, or requeues or replays canceled or failed work. After
  a restore, callers submit new requests and an administrator re-enables each
  entry point explicitly. Permanent organization purge is out of B11 scope and
  is registered to E08/I07.

### Recorded deviations and gates

- Dispatch permit. The plan asks for "a serialized permit under these locks so
  archive and membership mutation have a deterministic winner." The
  implementation (`lease_dispatch_permit.py`) works as lock, then decide, then
  record, then release, and only then performs the I/O. The short authority
  transaction rolls back and returns its connection before the provider send,
  tool call, backend call or child launch. No lock is held across that leaf
  call. The winner is decided when the permit takes its locks. A suspension,
  revocation or archive committed before that point is observed, as a denial
  or as the exact-lease archive bypass. One committed after the release is not
  seen by the in-flight leaf call, which runs to its end, and is observed at
  the next dispatch boundary. Writers therefore wait for at most one short
  transaction, never for a provider or tool call.
- Suspension. Suspension changes only `tenants.status` and `updated_at`, and
  records `tenant.suspend`/`tenant.resume`. Memberships, roles, refresh tokens,
  organizations, triggers and deployments are untouched. Queued and admitted
  work is not terminalized: pending inputs stay pending and are not claimed
  while suspended, running work ends at its next permit with
  `tenant_suspended`, and resume makes the inputs claimable again. Agent API
  keys keep the opaque B05 contract and answer `401 AGENT_API_KEY_INVALID`,
  never `tenant_suspended`, so a key does not reveal its company's state. This
  deviates from `org-authz-plan.html:953`, which answers every non-platform
  request of a suspended company with `403 tenant_suspended`.
- Archive of active work (lead decision, pending user confirmation). S05
  (`org-authz-plan.html:1989`) says archive leaves in-progress runs to finish
  and blocks only new ones. The implementation lets only a run that carries the
  materialization pair finish, through the closed lease contract. Every other
  active run fails, including a legacy run that is already `running`; its
  local task is also cancelled. Unprepared execution can still read
  configuration, memory, credentials and history after archive, so the closed
  lease contract cannot bound it.
- `settings.prepared_run_lease_enabled` defaults to `True`. The gateway also
  covers legacy runs. OpenAI moderation, fallback chains, `recursion_limit`,
  memory writes and tools needing live connection checks use the legacy
  runtime before any lease reservation. Independent jobs require a lease.
  Turning the flag off leaves previously marked runs under lease recovery
  (ADR-024 §8).
- Successful prepared trigger and Agent API runs ingest output files into
  tenant artifact storage during owner completion before scratch cleanup.
- Selected MCP tools bind to approved database definitions while materializing a run.
  This stage opens no MCP session. Calls after the marker use the server's
  configured call timeout and hold no materialization locks.
- Screen items without a 9.7 route have owners in the contract's screen-item
  table: operator company-admin invite/resend/revoke (S03/S04) belongs to the
  new follow-up B12-F1, because B12 only issues the first-admin link at
  creation; `allow_system_models` and system-resource fanout belong to E03,
  the monthly usage and limit column to H03, and secrets-namespace status to
  B16.
- Final-review F4 fixes are on the branch: member and role writes check the
  caller's own membership (enumeration-safe 404) before company status, and
  handing out a pending invitation's live token again records
  `tenant.invitation_reissue`. Two F4 findings are deferred hardening:
  F4-4, Agent API run errors keep raw exception text (pre-existing), and F4-5,
  the `Settings` repr shows `jwt_secret` and `encryption_keys` as plain `str`
  (a `SecretStr` change is still to do).
- Process tooling. The I1 review scripts of Task 10 were retired by the B-plan
  process change and have since been deleted; git keeps them. Most of the
  growth in type escapes (`Any` and similar) is in the Task 10 runtime
  modules.
- Gate waivers. `ruff format --check .` reports 74 files, all of them outside
  this branch's diff (pre-existing). The project facts checker
  (since deleted) already failed at baseline `6d5323ee` because four tracked
  `docs/exec-plans/active/org-authz-*.md` files are outside `active/` or
  `completed/`. This branch adds a fifth,
  `org-authz-company-administration-contract.md`. Moving the files is deferred
  because sealed `.omo` records cite these paths.
- Not yet executed: the dedicated `company-administration` PostgreSQL lane,
  canonical native `all`, and the migration roundtrip. The development sandbox
  blocks the Docker socket. Real lock contention and deadlock behaviour
  therefore remain unproven, because SQLite ordinary tests cannot show them.

## 조직 권한을 저장하고 투영하는 경계

### 마이그레이션 역할과 애플리케이션 역할

회사 전체에 적용하는 마이그레이션은 모든 회사의 행을 볼 수 있는 역할로 실행한다. 데이터 삭제나 형태 변경의 사전 검사는 쓰기 잠금 아래에서 수행한다. 일부 회사만 보거나 검사와 변경 사이에 쓰기가 들어오면 결과가 비어 있어도 안전을 보장할 수 없다.

서비스 계정에는 행 잠금과 회사별 정리에 필요한 행 단위 권한만 부여한다. 룸 테이블의 전체 작업 권한은 RLS로 제한할 수 없어 회수한다. 시작 시 RLS 우회 여부는 서비스 계정과 그 계정이 전환할 수 있는 역할까지 검사한다. [env](../../backend/alembic/env.py) · [i79_room_instruction_files](../../backend/alembic/versions/i79_room_instruction_files.py) · [test_i06_rls_roles](../../backend/tests/authz/test_i06_rls_roles.py)

### 감사와 실행 이력의 회사 귀속

회사 역할 변경 이력은 조직이 없는 회사 범위로 기록한다. 과거 행을 보정할 때는 당시 멤버십과 감사·권한 변경 기록이 한 회사를 뒷받침하는지 확인하고, 다운그레이드에서도 확인된 귀속을 지우지 않는다. 초기 조직 도입 전 사용자의 감사 이력에는 당시 마이그레이션이 지정한 기본 회사를 연결한다.

배포·트리거 실행은 부모가 먼저 삭제돼도 회사별 내보내기와 정리가 가능하도록 회사 ID를 보관한다. 여러 부모를 참조하는 이력은 남아 있는 각 연결의 회사가 맞아야 읽을 수 있다. 그래프가 직접 만든 체크포인트 테이블은 대화 소유권과 회사를 확인한 전용 어댑터에서만 읽는다. 실행의 감사 행을 쓸 때도 회사 잠금을 먼저 잡아 보관 처리와 잠금 순서를 맞춘다. [i69_tenant_role_audit_scope](../../backend/alembic/versions/i69_tenant_role_audit_scope.py) · [rls_manifest](../../backend/app/migrations/org_authz_v1/rls_manifest.py) · [conversation_run_delivery](../../backend/app/services/conversation_run_delivery.py) · [m89_audit_spend_org](../../backend/schema_drafts/org_authz/m89_audit_spend_org.py)

### 회사가 정해지기 전의 계정 조회

로그인·초대 수락·활성 조직 선택은 회사가 정해지기 전이므로 계정 디렉터리와 본인 소속을 읽을 수 있는 전용 세션을 사용한다. 이 세션은 대화·자격증명 본문을 읽지 않는다. 대체 소속을 찾지 못했는데 정지된 회사의 멤버십이 남아 있으면 정지 사유를 유지한다. 개인별 회사·조직을 만드는 가입 방식은 회사 격리를 제공하는 다중 회사 배포에서만 허용한다.

PostgreSQL의 회사 범위는 트랜잭션마다 다시 설정한다. 기존 세션의 범위를 잠시 좁히기 전에는 이전 범위의 쓰기를 먼저 반영해 잘못된 회사에서 실행되지 않게 한다. 감사에 남길 행위자 정보와 DB에서 접근을 제한하는 범위는 각각 설정한다. [config](../../backend/app/authz/config.py) · [org_context](../../backend/app/authz/org_context.py) · [database](../../backend/app/database.py) · [rls_manifest](../../backend/app/migrations/org_authz_v1/rls_manifest.py)

### 권한 변경의 커밋과 OpenFGA 반영

멤버십·공유 변경과 OpenFGA에 보낼 작업은 같은 DB 트랜잭션에 기록한다. 요청 세션은 작업을 넣고 플랫폼 처리기가 읽고 완료한다. 정상 경로에서는 커밋 후 응답을 돌려주기 전에 반영해 사용자가 방금 바꾼 권한을 다음 요청에서 사용할 수 있게 한다. 멤버십 처리기는 리소스 행을 가입 적격성 확인에만 사용한다. 리소스 고유 관계는 리소스 생성·변경 경로가 발행해 두 처리기가 같은 관계를 서로 덮어쓰지 않게 한다.

처리기는 룸을 먼저 확보한 뒤 부여 작업을 처리하고, 같은 관계에 대한 변경 순서를 지킨다. 성공한 반영을 기록한 뒤 마무리하며 남은 작업은 새 요청이 없어도 재시도한다. 잘못된 개별 행은 격리해 다른 철회까지 멈추지 않게 하고 대조 작업에 보고한다. 위임 마이그레이션을 되돌릴 때는 DB의 위임과 대기 작업을 지운 뒤 이미 발행된 OpenFGA 관계를 DB 기준으로 재구성한다. [f01_connection_delegation](../../backend/alembic/versions/f01_connection_delegation.py) · [membership_projection](../../backend/app/authz/membership_projection.py) · [outbox](../../backend/app/authz/outbox.py) · [grant_projection](../../backend/app/authz/grant_projection.py)

### 룸 권한의 판정 시각과 철회 대기

한 번의 룸 권한 일괄 검사에서는 같은 시각을 사용한다. 입력이 같은 결과도 해당 묶음 안에서만 재사용한다. 모델 메타데이터를 읽지 못하면 개별 검사로 진행한다. 룸 접근 기간은 커밋된 실효 권한 변경에 맞춘다. 같은 권한을 다시 부여해도 시작 시각은 유지하고, 뒤에 연장된 권한을 이전 만료 작업이 닫거나 소유권 이전 도중 잠시 닫지 않게 한다.

실행 허용 전에는 DB의 철회 표시를 확인한다. 프로세스 안의 알림은 다른 복제본보다 늦을 수 있고, 그룹 변경 중에는 사용자의 실효 멤버십이 아직 확정되지 않을 수 있다. 사용자 대신 일하는 에이전트에는 그 사용자에게 걸린 철회도 적용한다. [client](../../backend/app/authz/client.py) · [revocations](../../backend/app/authz/revocations.py) · [grant_validation](../../backend/app/authz/grant_validation.py)

### 플랫폼 카탈로그와 회사 관리 권한

운영자 계정으로 시드된 스킬과 MCP 서버가 있어 플랫폼 항목은 시스템 표시와 비어 있는 회사·조직 범위로 식별한다. 회사는 플랫폼 카탈로그의 허용된 하위 항목과 상태를 읽을 수 있고, 공용 설정 쓰기는 플랫폼이 맡는다. 회사 관리자는 플랫폼 모델을 사용할 조직만 좁힐 수 있다. 시스템 자격증명은 별도 운영자 경로에서 관리한다.

도구와 마켓플레이스 목록은 소유·플랫폼 정보를 후보 선별에 쓰고 호출자의 실제 조직 권한을 따로 검사한다. 플랫폼 스킬과 서버는 호출 조직에 연결된 권한으로 판정한다. 마켓플레이스의 강제 모드는 확인된 항목으로 페이지를 구성하고, 비교 모드는 기존 조회 결과를 유지한다. 일반 항목을 보는 권한은 운영자에게 자동 부여하지 않고 운영자 조정은 별도 경로에서 수행한다. [org_catalog_queries](../../backend/app/authz/org_catalog_queries.py) · [resource_gate](../../backend/app/authz/resource_gate.py) · [service](../../backend/app/marketplace/service.py) · [rls_policies](../../backend/app/migrations/org_authz_v1/rls_policies.py) · [company_models](../../backend/app/services/tenants/company_models.py)

### 등록·준비 상태의 조직 정책

마켓플레이스 설치도 회사에 리소스를 새로 만들어 직접 등록 때의 정책을 적용한다. 검토가 필요한 MCP 서버는 설치한 뒤에도 관리자가 검토해야 한다. 생성 기능 제한은 해당 정책을 강제할 때 적용하며 기존 모드와 비교 모드에서는 일반 구성원의 기존 생성 동작을 유지한다.

준비 상태도 실행이 적용할 권한으로 판정한다. 일부 유형만 인가를 강제할 때, 기존 소유자 검사가 적용되는 타인 리소스를 임의로 선택 사항으로 낮춰 실행 가능으로 표시하지 않는다. 소유자에게 연결을 요청하는 알림은 각 소유자의 회사 세션에서 본인 자격증명과 멤버십을 읽어 요청자에게 개인 연결 정보를 드러내지 않는다. [readiness_verdicts](../../backend/app/authz/readiness_verdicts.py) · [mcp](../../backend/app/marketplace/install/mcp.py) · [agent_readiness](../../backend/app/routers/agent_readiness.py) · [organization](../../backend/app/schemas/organization.py)

### 공유된 정의와 개인 실행의 열람 범위

표준 에이전트를 조직에 공유해도 각 사용자의 대화는 개인 범위에 남는다. 대화의 실행 귀속을 확인할 때는 실행 사용 권한을 확인한 공유 에이전트를 인정하고, 개인 빌더는 소유자 범위로 한정한다. 워크플로 공유도 정의의 실행·편집에만 적용하며 생성된 실행은 실행자에게 귀속한다.

공유 에이전트에 연결된 위임 계정은 공유 권한이 있는 사용자만 볼 수 있다. 일반 관리 권한으로는 계정 정보를 공개하지 않는다. 실행 준비 상태 상세는 설정을 볼 수 있는 호출자에게만 주고 차단 항목이 접근 불가능한 리소스의 ID를 드러내지 않게 한다. 접근 요청의 접수 응답도 숨김 대상과 사용할 수 없는 대상을 구별하지 않는다. 에이전트 상세 응답은 사용자가 볼 수 있는 상세형·실행자용 응답을 먼저 구별하고 기존 형식을 마지막에 해석해, 직렬화 과정에서 필드가 사라지거나 기존 응답 형태가 바뀌지 않게 한다. [conversation_run_scope](../../backend/app/authz/conversation_run_scope.py) · [share_access](../../backend/app/authz/share_access.py) · [share_targets](../../backend/app/authz/share_targets.py) · [error_codes](../../backend/app/authz/error_codes.py) · [agent_access](../../backend/app/schemas/agent_access.py)

### 위임의 갱신·철회와 계정 재연결

공유 서비스는 직접 부여한 권한과 이관된 공유 권한을 다룬다. 다시 공유하면 현재 멤버십을 확인하고, 남아 있는 과거 권한은 철회할 수 있게 한다. 보이지 않는 부여 기록의 ID로 리소스 유형을 알 수 없게 한다. 수동 소유권 이전은 별도 권한을 요구한다. 구성원 탈퇴 정리는 개별 이전과 다른 권한으로 처리하며 이미 제거된 구성원에게 남은 과거 부여도 정리한다.

계정을 빌려 쓰는 리소스를 에이전트에 새로 붙이려면 공유 권한과 명시적인 확인이 필요하다. 이미 공유한 에이전트가 빌려줄 계정을 바꾸거나 끊어진 연결을 다시 붙이면 현재 행위자의 위임을 다시 확정한다. 자동 복구는 증명된 리소스 연결만 되살리고 없어진 모델 자격증명 권한을 새로 만들지 않는다. 회사 카탈로그, 공유 수준, 소유권이 바뀌면 기존 위임도 다시 검사한다.

MCP 서버 위임은 허용한 실행 출처를 지정한다. 보관이나 정지 중에는 실행 진입을 막되 복원에 필요한 관계를 남긴다. 자격증명 모드 변경 역시 기존 사용자별 연결을 보존해 원래 모드로 돌아올 수 있게 한다. 리소스를 삭제할 때는 모든 인가 모드에서 사용자별 연결을 철회한다. [sharing](../../backend/app/authz/sharing.py) · [tuples](../../backend/app/authz/tuples.py) · [delegation_validator](../../backend/app/authz/delegation_validator.py) · [agent](../../backend/app/schemas/agent.py) · [agent_creation_service](../../backend/app/services/agent_creation_service.py)

### 알림의 수신 자격과 룸 감사 정보

사용량·승인·워크플로 알림은 수신자 소유의 대상에 연결하고, 워크플로 알림 단계마다 다른 알림을 남겨 병합 시간 안에 일어난 별개의 단계를 구별한다. 상태 전환과 같은 범위의 수신자·대상일 때만 발송 의사를 기록하고 실제 전달과 읽기 시점에도 현재 자격과 알림 설정을 확인한다.

룸 공유 감사는 일반 권한 변경 경로에서 들어온 경우에도 허용 목록에 있는 작업 표시만 저장한다. 요청 본문이 감사 메타데이터에 남지 않게 한다. [grant_audit](../../backend/app/authz/grant_audit.py) · [notification_queries](../../backend/app/authz/notification_queries.py) · [test_chat_notification_outbox](../../backend/tests/test_chat_notification_outbox.py)

### 자격증명을 관리로 공유받은 사람

자격증명을 관리로 공유받은 사람은 소유자가 아니어도 이름과 사용 상태를 바꾸고, 연결을 테스트하고, 감사 기록을 보고, 삭제할 수 있다. 저장된 비밀값은 보이지 않지만 새 값으로 바꿀 수 있고, 바뀐 값은 그 자격증명을 쓰는 모든 도구와 에이전트에 바로 적용된다. 공유와 OAuth 재연결은 소유자만 한다. 권한을 OpenFGA로 집행하지 않는 설치에서는 소유자만 자격증명을 다룬다.

소유자가 아닌 사람이 값을 고칠 때는 저장된 비밀값을 모두 새로 넣어야 한다. 비밀값을 남긴 채 주소만 바꾸면 다음 연결 테스트나 도구 호출이 그 키를 새 주소로 보내기 때문이다. 정의에 없는 필드도 비밀값으로 본다. 연결 테스트가 보내고 받은 내용, 감사 기록의 오류 원문과 세부 정보에는 키나 다른 사람의 검색어가 섞일 수 있어 소유자에게만 돌려준다. 감사 기록의 행위자, IP, 브라우저 정보는 관리로 공유받은 사람에게도 보인다.

소유자와 관리로 공유받은 사람은 자격증명 상세 창에서 값을 바꾼다. OAuth 유형은 소유자가 다시 인증으로 연결하므로 이 버튼이 없고, 다시 인증은 OAuth 유형에만 있다. 유형 목록을 불러오지 못하면 소유자에게 다시 인증을 그대로 보인다. 값을 바꿔도 꺼 둔 자격증명은 꺼진 채로 남고, 거절된 키에 붙은 인증 필요와 만료 표시만 지운다. 이 표시가 남으면 새 키를 넣어도 에이전트가 연결이 필요하다고 안내한다. 채팅의 키 교체는 끊긴 연결을 되살리는 동작이므로 같은 창을 쓰되 자격증명을 함께 켠다. [값 바꾸기 창](../../frontend/src/components/readiness/shared-key-replace-dialog.tsx) · [값 바꾸기 검증](../../frontend/tests/components/credential/credential-value-replace.test.tsx)

개인 계정 유형을 공유하지 못하게 하기 전에 만든 공유는 회수하지 않았다. 그렇게 남은 관리 권한으로는 수정과 연결 테스트를 하거나 감사 기록을 볼 수 없다. 서비스는 라우터가 `credential#can_edit`을 허용한 자격증명 하나에만 소유자 조건을 풀고, 요청한 사람이 지금도 조직 구성원인지 다시 확인한다. 연결 테스트는 이 확인을 마친 뒤에 키를 보낸다. [mutation_scope](../../backend/app/credentials/mutation_scope.py) · [service](../../backend/app/credentials/service.py) · [credentials](../../backend/app/routers/credentials.py) · [관리 권한 검증](../../backend/tests/authz/test_d04_credential_model_routes.py) · [자격증명 화면 권한](../../frontend/tests/pages/authz/credentials-permissions.test.tsx)

### 스킬을 편집이나 관리로 공유받은 사람

스킬을 편집으로 공유받은 사람은 소유자가 아니어도 이름, 설명, 본문, 파일, 필요한 도구를 저장하고 이전 버전으로 되돌린다. 관리로 공유받은 사람은 삭제도 한다. 자격증명 연결, 마켓 게시, 대화로 개선, 유료 평가 실행은 소유자만 한다. 권한을 OpenFGA로 집행하지 않는 설치에서는 소유자만 스킬을 고친다. 서비스는 라우터가 권한을 확인한 스킬 하나에만 소유자 조건을 풀고, 요청한 사람이 지금도 조직 구성원인지 다시 확인한다.

스킬 검사를 켠 회사에서는 새 버전이 검사를 통과해야 다른 사람이 쓴다. 소유자가 아닌 사람이 바꾸어도 검사는 소유자의 이름으로 신청하고, 감사 기록에는 바꾼 사람을 행위자로, 소유자를 대상의 소유자로 남긴다. 계정을 지우면 그 사람이 남의 스킬에 만든 버전은 스킬 소유자에게 넘겨 버전 기록을 지킨다.

키가 필요한 스킬은 소유자가 아닌 사람이 바꾼 버전을 소유자가 확인해야 연다. 바꾸기 전이나 바꾼 뒤의 버전이 자격증명을 요구하거나 연결된 키가 남아 있으면 키가 필요한 스킬로 보고, 판단할 기록이 없으면 확인을 요구한다. 확인은 소유자만 할 수 있고 그 버전의 파일에만 유효하다. 확인하지 않은 변경은 다음 버전에도 이어지므로, 그 위에 다시 저장하거나 그 버전으로 되돌려도 확인이 필요하다. 소유자가 대화로 개선하거나 마켓 버전으로 덮어쓸 때도 원본에 남은 변경을 함께 확인한다. 소유자는 확인하기 전에 버전 기록에서 바뀐 파일을 비교할 수 있지만, 스킬 자체는 확인할 때까지 닫혀 있다. 계정을 지워 소유자에게 넘어온 버전도 다른 사람이 바꾼 것으로 본다. 소유권을 넘기면 새 소유자가 확인한다. 이런 스킬의 승인 기본값은 소유자가 아닌 사람이 더 느슨하게 바꿀 수 없다.

스킬 검사를 끄거나 관찰만 하는 회사에는 확인을 기다리는 단계가 없다. 그래서 키가 필요한 스킬의 본문, 파일, 필요한 도구, 되돌리기는 소유자만 하고, 이름과 설명은 편집으로 공유받은 사람도 저장한다. [change_scope](../../backend/app/skills/change_scope.py) · [owner_check](../../backend/app/skills/intake/owner_check.py) · [편집 권한 검증](../../backend/tests/authz/test_skill_editor_save.py) · [소유자 확인 검증](../../backend/tests/authz/test_skill_owner_check.py) · [PostgreSQL 검증](../../backend/tests/integration/test_skill_shared_change.py) · [화면 검증](../../frontend/src/components/skill/__tests__/skill-intake-panel.test.tsx)

검사를 켰던 회사가 검사를 끄거나 관찰로 바꾸면, 검사 기록이 있는 스킬도 검사 없이 추가한 스킬처럼 쓴다. 예전 결정은 그때의 정책에 묶여 있고 이 회사에서는 다시 검사할 수 없으므로 유효한 결정을 요구하지 않는다. 대신 통과하지 못한 기록은 계속 지킨다. 검사할 때 내린 결정을 반입 기록에 남기므로, 검사가 막은 파일, 관리자가 거절했거나 검토하던 파일, 확인을 기다리던 버전은 나중에 규칙을 풀거나 기록이 만료되거나 이름을 바꾸거나 다른 버전으로 되돌려도 닫혀 있다. 같은 파일을 그 뒤에 승인했으면 연다. 검사한 적이 없거나 검사를 끝내지 못한 버전, 관찰하는 동안 나온 결과는 막지 않는다. 관찰하는 동안 다시 검사해도 예전 결정은 바뀌지 않는다. 유예 중이던 버전은 유예가 끝날 때까지 쓴다. 검사 없이 받은 마켓플레이스 업데이트도 새 버전으로 남긴다. 회사가 실행을 멈췄거나 플랫폼이 막은 원본이어도 닫는다. 검사를 다시 켜면 새로 검사할 때까지 닫힌다. [without_review](../../backend/app/skills/intake/without_review.py) · [검증](../../backend/tests/authz/test_skill_inspection_turned_off.py)

### 자격증명 연결과 전송 목적지

개인 계정 유형은 대여하거나 양도할 수 없다. 전송 호스트의 기본값은 자격증명 정의별로 정하고 이전 데이터에도 해당 유형에만 적용해 범용 HTTP 자격증명의 허용 범위를 넓히지 않는다. IP 주소는 소유자가 명시적으로 등록할 때만 목적지로 인정한다. 호스트가 비어 있는 기존 자격증명은 경고 모드에서 운영자가 보완할 수 있도록 기록한다.

회사 공용 자격증명으로 MCP 서버를 점검하려면 현재 그 서버의 조직에 사용이 허용돼야 한다. MCP 앱의 원격 권한 검사 동안 사용자의 연결이 바뀔 수 있으므로 확인한 연결 식별자와 상태를 결과 사용 전에 다시 읽는다. [mcp_probe_scope](../../backend/app/authz/mcp_probe_scope.py) · [allowed_hosts](../../backend/app/credentials/allowed_hosts.py) · [domain](../../backend/app/credentials/domain.py) · [apps_binding_connection](../../backend/app/mcp/apps_binding_connection.py) · [destination](../../backend/app/outbound/destination.py)

### MCP OAuth 서버 식별과 클라이언트 등록

MCP OAuth는 현재 연결할 서버에서 대상 리소스를 정하고, 발견한 발급자와 자격증명 소유자를 한 번만 쓸 수 있는 인증 상태에 묶는다. 콜백에서 이 연결을 검증하는 절차는 수동 등록 서버에도 적용한다. 게이트웨이 배포에서는 보호 대상 메타데이터 탐색도 실제 호출 경로를 따르며 서버 주소 자체가 메타데이터를 반환하는 경우도 지원한다.

공개 기본 주소에 접근할 수 있는 배포만 클라이언트 메타데이터 문서 주소를 등록 방식으로 제시한다. 폐쇄망은 다른 등록 방식을 사용한다. 이전 메타데이터 문서 ID가 수동으로 사전 등록한 ID로 해석되지 않게 현재 등록 방식을 다시 판별한다. [mcp_oauth2](../../backend/app/credentials/definitions/mcp_oauth2.py) · [mcp_oauth_discovery](../../backend/app/credentials/mcp_oauth_discovery.py) · [mcp_oauth_prepare](../../backend/app/credentials/mcp_oauth_prepare.py)

### 자격증명 암호문과 키 회전

암호문에는 형식 버전을 기록하고 회사 암호문은 원래 회사와 저장 위치에 묶어 다른 위치로 옮겨 해독할 수 없게 한다. 새 암호문은 구성된 키 목록의 첫 키로 작성하며 활성 키가 없으면 Cipher V2를 시작할 수 없다. 회사 데이터 키를 감쌀 때는 불변인 키 버전을 사용한다. 포장 키만 교체해도 기존 데이터는 계속 읽을 수 있고 데이터 키 회전 시에는 새 버전을 구별할 수 있다. [cipher](../../backend/app/security/cipher.py) · [config](../../backend/app/config.py)

### 공개 대화 링크와 첨부 파일

한 대화에는 활성 공개 링크를 하나만 유지한다. 동시 생성은 먼저 저장된 링크를 돌려준다. 읽을 때는 스냅샷 캐시보다 먼저 토큰과 현재 회사·조직·공유 정책을 확인하고 소유자의 철회는 현재 멤버십을 확인한 뒤 캐시에도 즉시 반영한다.

인증된 대화의 첨부를 불러오는 경로는 공개 스냅샷에서 사용하지 않는다. 다른 대화의 메시지를 참조하면 체크포인트를 읽기 전후에 현재 권한을 확인하고, 파일은 메시지의 차단 표시로 내용을 가릴 수 없으므로 별도의 공개 가능 여부와 버전을 검사한다. 기존 파일에 현재 버전 포인터가 없을 때만 최신 버전을 사용한다. 포인터가 있지만 유효하지 않으면 다른 버전으로 바꾸지 않는다. [queries](../../backend/app/conversation_reference/queries.py) · [shares](../../backend/app/routers/shares.py) · [test_ag_ui_attachment_access](../../backend/tests/test_ag_ui_attachment_access.py) · [messages](../../backend/app/services/chat/messages.py) · [share_service](../../backend/app/services/share_service.py)

### 요청과 분리된 실행의 권한 재확인

플랫폼 워커는 선점·복구에 필요한 식별 정보만 읽고, 원래 회사 세션에서 현재 행위자의 권한과 정책을 검증한 뒤 입력·구성·체크포인트를 연다. 복구 워커와 API는 같은 인가 서비스를 사용한다. 자격증명을 여는 일은 권한 검사와 분리한다. 실행 준비는 이미 확인한 리소스 판정을 사용할 수 있고 마스킹용 읽기는 토큰 갱신이나 쓰기 잠금 없이 적용할 값을 찾는다.

배포 키 사용 시에는 키 소유자의 현재 배포 권한도 필요하다. 대기한 평가의 실제 시작, 장시간 이력 조회의 반환, 분리된 워커의 모델 호출과 정산 시점에는 요청의 예전 판정에 의존하지 않는다. 권한이 철회되면 본문을 다시 읽지 않고 필요한 종료 상태만 기록한다. [run_resolution](../../backend/app/credentials/run_resolution.py) · [worker](../../backend/app/jobs/worker.py) · [agent_api](../../backend/app/routers/agent_api.py) · [conversation_run_recovery](../../backend/app/services/conversation_run_recovery.py) · [conversation_run_steer_rollover](../../backend/app/services/conversation_run_steer_rollover.py) · [skill_evaluation_worker_state](../../backend/app/services/skill_evaluation_worker_state.py)

### 개인 대화 간 위임 작업의 귀속

두 개인 대화를 연결하는 작업은 양쪽 실행과 참여자 귀속이 맞아야 저장한다. 귀속 정보가 없는 과거 입력은 일치하는 개인 부모의 범위만 이어받는다. 트리거가 실행 기록이나 대화 생성 전에 발화한 경우에는 트리거와 사용자 귀속을 확인하고 룸 실행과 연결된 기록을 개인 이력에서 제외한다. 이전 위임 자식은 고정된 부모와 역할 정보로 식별하고, 고정 계정과 사용자별 계정 방식 중 어느 쪽인지 구별할 수 없으면 두 권한을 모두 확인한다.

외부 인가 조회 뒤에는 연결과 현재 행위자의 멤버십·권한을 다시 확인한다. 작업 목록은 소유자가 하나로 확정된 범위만 노출하고 허용된 자식으로 페이지를 구성해 숨겨진 분기가 오프셋에 드러나지 않게 한다. 기존 작업 링크로 진행 상태를 보거나 취소할 때도 현재의 위임이 필요하다. [rls_policies](../../backend/app/migrations/org_authz_v1/rls_policies.py) · [test_ag_ui_legacy_child_authority](../../backend/tests/test_ag_ui_legacy_child_authority.py) · [ag_ui_retry](../../backend/app/services/ag_ui_retry.py) · [child_task_read_bindings](../../backend/app/services/child_task_read_bindings.py) · [independent_job_cancellation](../../backend/app/services/independent_job_cancellation.py)

### 실행 행위자와 비용 귀속

실행에는 요청자·과금 주체, 실제 호출자, 리소스 소유자를 구분해 기록한다. 대화와 워크플로의 실행 주체는 사람이며 트리거와 배포 API 키는 고정 에이전트로 귀속한다. 검색도 실행 진입점이 정한 권한·과금 주체를 사용한다. 모델이 만든 인자나 저장된 도구 설정으로 이를 바꿀 수 없게 한다. [conversation_run](../../backend/app/models/conversation_run.py) · [attribution](../../backend/app/tenancy/attribution.py) · [domain](../../backend/app/tools/domain.py)

### 자동 목표 실행 한도의 상한

조직은 자동 목표 실행 한도를 회사 한도 안에서 좁힐 수 있다. 운영자가 상한을 둔 항목은 회사와 조직 모두 해당 상한을 따라 하위 설정으로 예산을 확대할 수 없게 한다. [feature_settings](../../backend/app/feature_settings.py)

### 로그인 세션과 SSO 신뢰 변경

로그인 세션은 인증 방식과 SSO 회사를 보존해 이후 회사 정책을 다시 적용할 수 있게 한다. 이 정보가 없는 과거 세션은 비밀번호로 로그인한 것으로 해석한다.

OIDC 이메일 클레임을 신뢰할지 바꾸면 로그인할 수 있는 계정이 달라지므로 연결을 다시 시험한다. 단순 클레임 매핑 편집에는 같은 조건을 요구하지 않는다. 다른 회사의 도메인 소유 여부가 드러나지 않도록 이미 확인된 도메인은 DNS 확인 실패와 같은 결과를 반환한다. [refresh_token](../../backend/app/models/refresh_token.py) · [connections](../../backend/app/services/sso/connections.py) · [domains](../../backend/app/services/sso/domains.py)

### 구성원 상태와 조직 보관의 동시 변경

에이전트를 생성하거나 검색 정책을 저장할 때는 회사·조직 잠금을 정해진 순서로 잡고 멤버십과 현재 상태를 다시 읽는다. 기다리는 동안 보관된 조직에 에이전트가 생기거나 이미 철회된 권한으로 정책이 수정되는 일을 막는다. 회사를 탈퇴하거나 정지되면 소속 조직의 멤버십 상태에도 반영한다.

조직을 보관하기 전에는 조직 잠금 아래에서 실행 대상 목록을 다시 확인한다. 활성 조직만 보관할 수 있게 해 정지 조직을 보관했다 복원하는 방식으로 정지가 풀리지 않게 한다. [agent_creation_service](../../backend/app/services/agent_creation_service.py) · [research_search_policy](../../backend/app/services/research_search_policy.py) · [member_exit](../../backend/app/services/tenants/member_exit.py) · [organization_archive_enumeration](../../backend/app/services/tenants/organization_archive_enumeration.py)

### 사용자별 빌더의 동시 생성

사용자별 빌더는 조직과 사용자로 결정한 식별자를 기준으로 최초 생성 요청을 직렬화한다. 기존 설치에 식별자가 서로 다른 빌더가 여러 개 있으면 생성 순서가 빠른 행을 재사용해 사용자가 계속 같은 빌더에 연결되게 한다. [skill_builder_hidden_agent](../../backend/app/services/skill_builder_hidden_agent.py)

### 초대 재발송과 반복 요청

재발송은 원래 초대 취소, 새 초대 해시, 감사 기록을 함께 커밋한다. 같은 재발송을 반복하면 원 요청과 연결된 대체 초대를 확인해 돌려준다. 서명 키 교체로 저장된 해시와 맞지 않는 초대 토큰은 응답에 싣지 않는다. [invitation_resend](../../backend/app/services/orgs/invitation_resend.py)

### 회사의 보존 정책·내보내기·삭제

업그레이드가 기존 데이터를 자동으로 지우지 않도록 기간이 지난 데이터를 지우는 보존 작업과 회사 삭제 작업은 명시적으로 활성화한다. 유예 기간의 예약과 취소는 계속 사용할 수 있다. 이전 클라이언트가 보내지 않는 조직 보관 기간은 설정 교체 때도 보존한다. 잘못 저장된 개별 값만 기본값으로 복구하고 다른 유효한 기간은 유지한다.

회사 내보내기는 허용 판정과 데이터 읽기에 같은 스냅샷을 사용하고 진행률은 별도 세션에 기록한다. 회사 내보내기 권한에는 개인의 룸 열람 권한이 포함되지 않으므로 보호된 미리보기·룸의 원본 대화 사본·자격증명 재료를 제외하고, 룸 업무 기록에는 그 기록의 공개 규칙을 적용한다.

회사 삭제는 복합 외래 키의 모든 열로 귀속을 확인한다. 지연 검사하는 룸 보충 자료의 참조 무결성도 삭제 트랜잭션 안에서 유지하고, 삭제 영수증은 회사 행이 사라진 뒤에도 남긴다. [config](../../backend/app/config.py) · [retention](../../backend/app/services/orgs/retention.py) · [tenant_data_scope](../../backend/app/services/platform/tenant_data_scope.py) · [tenant_exports](../../backend/app/services/platform/tenant_exports.py)

## 화면과 작업자가 다시 확인하는 권한

### 화면에서 권한을 확인하는 기준

조직 사용량 화면은 조직 요약에 관리자 또는 감사자 역할이 있을 때만 사용량을 표시한다. 서버는 회사에서 상속된 사용량 열람 권한도 판정하지만 이 화면에는 회사 역할 정보가 전달되지 않아 이를 추정하지 않는다. [화면 판정](../../frontend/src/features/organizations/lib/access.ts) · [서버의 조직 권한](../../backend/app/authz/model.fga)

열 수 없는 에이전트와 없는 에이전트는 같은 화면을 보여 준다. 저장된 자격증명의 공유 여부는 공유 창에서 현재 권한으로 확인한다. 행의 편집·공유 버튼은 서버가 보낸 권한 목록을 따른다. 생성 중인 로컬 초안은 작성자가 편집할 수 있고, 구형 응답임을 아는 소유 목록에만 소유자 기본값을 적용한다. 권한 조회가 끝나지 않은 행과 실행 전용 응답에는 편집 기능을 열지 않는다. 스킬 자료와 버전은 보기 권한으로 탐색하지만 편집·되돌리기와 에이전트 설정의 테스트 채팅에는 편집 권한이 필요하다. 기능별 집행 전에는 기존 생성 동작을 제공하며 최종 허가는 서버가 판단한다. [행 권한 판정](../../frontend/src/lib/authz/permissions.ts) · [스킬 권한 검증](../../frontend/tests/pages/authz/skill-studio-permissions.test.tsx) · [테스트 채팅 권한](../../frontend/tests/pages/authz/agent-settings-permissions.test.tsx) · [자격증명 목록](../../frontend/src/app/settings/credentials/page.tsx)

조직 관리 메뉴는 서버가 계산한 기능 권한으로 연다. 회사 관리자는 조직 관리 역할이 없어도 관리할 수 있고, 플랫폼 관리 화면은 설치 조건과 DB에 저장된 현재 운영자 자격을 모두 확인한다. 개인 사용량·감사 화면은 역할과 관계없이 본인 자료만 읽으며 조직 전체 기록은 별도 관리 권한으로 조회한다. [조직 관리 권한](../../frontend/src/features/organizations/components/org-catalog-content.tsx) · [사용량·감사 범위](../../frontend/tests/pages/authz/usage-audit-scope.test.tsx) · [운영자 권한 변경 검증](../../backend/tests/authz/test_tenant_context_api.py)

### 공유 요청과 권한 회수

구성원이 요청할 수 있는 권한은 편집 수준까지다. 룸 참여는 초대로만 가능하므로 내부 서비스에도 같은 제한을 둔다. 숨겨진 대상의 요청 결과는 레코드를 만들었는지 드러내지 않는 빈 202로 전달한다. 그 밖의 거절은 상태와 오류 코드를 함께 읽어 재요청 가능 여부를 안내한다. 요청 중복과 수량 제한은 조직 잠금 안에서 검사해 동시 접수를 직렬화한다. 만료는 상태 전이로 남기고 사용자가 결정한 승인·거절과 감사 기록을 구분한다. 수신자는 일반 회수 권한이 없어도 자신에게 직접 부여된 권한을 반납할 수 있다. [접근 요청 응답](../../frontend/src/lib/api/access-requests.ts) · [룸과 권한 수준](../../backend/app/authz/access_request_rules.py) · [요청 접수](../../backend/app/authz/access_requests.py) · [내 권한 반납](../../frontend/src/components/sharing/access-list.tsx)

권한을 회수할 때는 같은 투영 키를 잠그고 아직 유효한 권한을 다시 센다. 마지막 권한이 사라진 뒤에도 이전 튜플이 남아 있는 동안에는 DB의 회수 표시가 접근을 막는다. 회사 관리자 강등과 회사 멤버십 정지는 영향을 받는 모든 조직에 표시한다. 회사 전체 삭제에만 회사 단위 삭제 게이트가 이 역할을 맡는다. 회수 건수가 0이라는 결과는 프로세스별로 1초 동안만 재사용하며, 자체 커밋은 그 결과를 즉시 무효화한다. 소유권을 넘긴 사용자가 관리자 권한까지 잃으면 열려 있던 공유 목록을 닫는다. [공유 키 회수](../../backend/tests/authz/test_grants_revoke.py) · [회사 권한 회수](../../backend/tests/authz/test_membership_tuple_sync_company.py) · [회수 캐시](../../backend/tests/authz/test_revocation_overlay.py) · [양도 후 공유 화면](../../frontend/src/components/sharing/transfer-ownership-section.tsx)

### 공유 에이전트가 사용하는 계정

개인 계정 자격증명은 공유·양도·회사 공용 등록 대상에서 제외한다. 회사 공용 자격증명의 저장값은 편집 화면에 되돌려 주지 않는다. 에이전트 공유나 설정 변경으로 다른 사람이 쓸 수 있는 계정이 늘어나면 서버가 계산한 목록을 보여 주고 확인을 받은 뒤 같은 변경을 재요청한다. 조직 행을 잠근 뒤 새 연결에만 위임자와 권한을 기록해, 이미 있던 연결을 다시 저장하는 동작이 권한을 새로 부여하지 않도록 한다. 기존 HTTP 자격증명의 전송 대상은 실제 HTTP 도구 URL에서 확인한 호스트명으로만 보충한다. IP 리터럴이나 출처가 불분명한 값은 추가하지 않는다. [위임 확인](../../frontend/src/components/sharing/delegation-confirm-host.tsx) · [회사 자격증명](../../frontend/src/features/company-settings/components/company-credential-dialog.tsx) · [기존 연결 검증](../../backend/tests/authz/test_f02_delegation_sync.py) · [전송 호스트 보충](../../backend/tests/authz/test_f11_migration_and_ratchet.py)

로그인 전 경로는 로그인 전용 CSRF 토큰이나 OIDC 상태로 요청을 확인한다. 세션용 CSRF를 먼저 요구하면 로그인을 시작할 수 없다. 이미 로그인한 사용자가 OAuth 계정을 연결할 때는 클릭한 순간 창을 열고, 예상한 출처에서 해당 자격증명의 완료 메시지를 받은 뒤 연결 상태를 다시 읽는다. [로그인 경로 검증](../../backend/tests/authz/company_route_inventory.py) · [계정 연결 완료 처리](../../frontend/src/lib/hooks/use-oauth-completion.ts)

### 다른 사람의 도구를 쓴 대화를 여는 기준

내 에이전트나 하위 에이전트가 공유받은 도구와 MCP 서버를 쓰거나, 쓰던 도구의 소유권이 다른 사람에게 넘어가도 대화는 열린다. 권한은 실행을 시작할 때 확인한다. 채팅과 백그라운드 작업에서는 모델이나 도구를 부를 때마다 다시 확인한다. 권한이 없거나 회수된 도구는 실행에서 빠지고, 필수 도구이면 새 질문을 `409 agent_not_ready`로 거절한다. 그 사이에 권한이 회수되면 실행을 멈춘다. 팀에 참여하거나 팀 메시지를 주고받을 때는 따로 묻지 않고 다음 모델·도구 호출에서 확인한다. 모두에게 설치된 도구는 빌린 도구로 보지 않는다. 공용 키로 부르는 도구에는 그 도구의 소유자가 연결한 키만 쓴다. 지난 대화는 권한과 관계없이 연결된 도구의 키를 가리고 보여 준다. 다만 팀원의 보고에 기댄 답변은 [다시 읽을 권한](../../backend/app/authz/reread_rights.py)이 있을 때만 보여 준다. 권한을 OpenFGA로 집행하지 않는 설치에서는 전처럼 내 도구만 쓴 대화만 연다.

대화를 읽을 때는 그때 연결된 키만 알 수 있다. 그래서 다른 사람이 빌려준 키는 도구 결과를 저장하기 전에도 지운다. 도구를 떼거나 소유자가 키를 바꾼 뒤에도 남지 않게 하기 위해서다. 빌려준 도구의 설정에 직접 적은 키는 이름으로 찾고, 헤더는 흔한 것만 남기고 모두 지운다. 다른 사람의 키를 확인할 수 없으면 대화와 새 질문을 `503 CONVERSATION_KEYS_UNAVAILABLE`로 닫고 이유를 알린다. 공유받은 에이전트와의 대화도 같다. 내 키를 열 수 없는 경우에는 닫지 않는다. 디버그 추적에는 하위 에이전트의 지침도 나온다. 그래서 내 에이전트의 대화에 다른 사람의 하위 에이전트가 참여했으면, 지금은 뗐더라도 그 에이전트의 설정을 볼 권한이 있어야 연다. [실행 중 권한 확인](../../backend/app/authz/lent_tools.py) · [읽을 때 가리기](../../backend/app/services/chat/secrets.py) · [저장 전에 지우기](../../backend/app/tool_gateway/borrowed_keys.py) · [대화 검증](../../backend/tests/test_shared_capability_reads.py) · [저장 검증](../../backend/tests/tool_gateway/test_borrowed_keys.py)

### 에이전트를 편집으로 공유받은 사람

에이전트를 편집으로 공유받은 사람은 소유자가 아니어도 이름, 설명, 지침, 모델, 시작 질문, 연결을 저장한다. 권한을 OpenFGA로 집행하지 않는 설치에서는 소유자만 저장한다. 잠금과 조회는 소유자가 아니라 회사와 조직으로 좁히고, 새로 더하는 도구·MCP 도구·스킬·하위 에이전트만 저장하는 사람의 권한으로 확인한다. 이미 연결된 것은 소유자가 고른 것이므로 다시 묻지 않는다. 감사 기록에는 고친 사람을 행위자로, 소유자를 대상의 소유자로 남긴다.

소유자를 보호하는 설정은 소유자만 바꾼다. 모델 연결, 자격증명 사용 방식, 도구 승인, 과거 대화 참고, 실행 단계 한도, 사람에게 확인받기, 개인정보 보호, 모델·도구 호출 한도, 안전 규칙이 여기에 든다. 목록과 비교는 `agent_owner_settings` 한 곳에 있고 설정 화면, 대화로 수정하기, 도구 승인, 안전 규칙이 함께 쓴다. 서버에 저장된 값과 비교하므로 편집자의 화면이 전체 설정을 그대로 다시 보내면 저장된다. 하나라도 다르면 요청 전체를 `403 owner_only_settings`로 거절하고 어느 설정인지 알려 준다. 소유자가 아닌 사람이 연결한 도구와 스킬은 소유자가 도구 승인에서 바꿀 때까지 실행 전에 확인을 받는다. 누가 연결했는지(`delegated_by`)를 실행할 때마다 보고 정하므로 이미 시작한 대화에도 적용되고, 따로 설정을 저장하지 않는다. 소유권을 넘기면 전 소유자가 연결한 전 소유자의 도구도 새 소유자가 정할 때까지 확인을 받는다. 소유자나 플랫폼이 만든 것과 읽기만 하는 도구는 원래 승인 기본값을 따른다. 편집자가 대화로 수정하기에서 미들웨어, 모델 값, 자격증명 사용 방식을 바꿀 때 그사이 다른 사람이 저장한 값이 있으면 덮어쓰지 않는다.

편집자가 새로 고른 모델과 대체 모델은 편집자가 쓸 수 있는 모델 목록에 있어야 한다. 편집자의 선택 때문에 소유자가 이 에이전트에 쓰지 않던 키가 쓰이면 안 되므로, 지금 모델과 제공자와 주소가 같은 모델로만 바꿀 수 있다. 소유자가 키를 연결하지 않았거나 연결한 키를 지금 쓸 수 없으면 모델의 기본 키도 같아야 한다. 새 대체 모델의 기본 키가 소유자의 다른 개인 키여도 거절한다. 모두 모델 연결을 바꾸는 것으로 보고 `owner_only_settings`로 거절한다. 이미 쓰는 모델은 다시 묻지 않는다. 화면에서 고르기 전에 알 수 있도록, `GET /api/agents/{id}/owner-only-models`가 편집자의 모델 목록 가운데 저장하면 거절될 모델을 같은 기준으로 알려 준다.

소유자는 어느 모델이든 고를 수 있다. 다만 연결한 키가 가던 곳과 제공자나 주소가 다른 모델이면 키도 함께 골라야 하며, 모델만 보내면 `422 model_key_mismatch`로 거절한다. 전에 어긋난 채 저장된 에이전트는 모델을 바꾸지 않는 한 다른 설정을 계속 저장할 수 있다. 대신 실행할 때 연결된 키가 모델과 다른 제공자의 키이면 키를 보내지도, 다른 키로 바꾸지도 않고 `llm_credential_required`로 멈춘다. `openai_compatible` 키는 원래 자기 주소로만 가므로 멈추지 않고 전처럼 건너뛴다. 채팅, API, 예약, 워크플로, 하위 에이전트가 모두 이 확인을 거치며, 하위 에이전트의 키가 어긋나도 실행을 시작하지 않고 어느 에이전트인지 알려 준다. 시작 전 점검도 실행과 같은 기준으로 준비되지 않았다고 답하고, 키의 소유자이면 그 에이전트의 설정으로 보낸다. 실행하는 사람이 소유자의 키를 쓰지 않고 자기 키로 돌리는 에이전트는 막지 않는다. 설정 화면은 저장하기 전에, 그리고 어긋나 있는 동안 무엇을 고쳐야 하는지 알려 주고 모델과 키를 한 번에 고르게 한다. 저장 확인은 설정 화면과 대화로 수정하기가 함께 쓴다. [모델 선택](../../backend/app/services/model_service.py) · [키 결정](../../backend/app/agent_runtime/credential_resolution.py) · [검증](../../backend/tests/authz/test_shared_agent_model.py) · [화면 검증](../../frontend/tests/pages/authz/agent-settings-permissions.test.tsx)

보는 사람이 볼 수 없는 연결은 종류별 개수만 답하고 이름이나 ID를 주지 않는다. 그 연결의 도구 승인과 백그라운드 실행 설정도 답에서 빼고, 지침 미리보기에도 넣지 않는다. 설정 화면은 보여 준 연결을 `shown_link_ids`로 함께 보낸다. 저장은 화면에 보이지 않았던 연결과 「필수」 표시, 그 설정을 그대로 두고, 화면에 보였는데 빠진 것만 뗀다. 화면을 연 뒤에 볼 수 있게 된 연결도 남는다. 볼 수 없는 연결은 소유자가 한꺼번에 뗄 수 있다. 전체 목록을 직접 만드는 메인 비서의 저장에는 이 규칙을 걸지 않는다. 공유받은 도구나 스킬이 연결된 에이전트도 도구 승인 표를 열 수 있고, 볼 수 없는 연결은 표에서 뺀다. [소유자 설정](../../backend/app/authz/agent_owner_settings.py) · [저장](../../backend/app/services/agent_update_service.py) · [보이는 연결](../../backend/app/authz/agent_projection_scope.py) · [보이지 않는 연결의 설정](../../backend/app/authz/agent_unseen_policy.py) · [더한 연결의 승인](../../backend/app/approvals/attached.py) · [저장 검증](../../backend/tests/authz/test_shared_agent_save.py) · [동시 저장 검증](../../backend/tests/integration/test_shared_agent_save_pg.py) · [화면 권한 검증](../../frontend/tests/pages/authz/agent-settings-permissions.test.tsx)

### 초대장을 열고 조직에 들어갈 때

초대 화면에서 미로그인은 정상적인 진입 상태다. 초대 토큰은 이동 경로 이름, 일반 화면, 로그에 표시하지 않고 사용자가 복사를 선택할 때만 전달한다. 동일 초대의 재시도 응답에 토큰이 있어도 같은 원칙을 적용한다. 이전에 발급한 조직 초대는 저장된 해시로 검증하므로 서명 키 교체 뒤에도 원본 링크를 쓸 수 있다. 기존 초대를 다시 요청할 때 재생성한 값이 해시와 다르면 메타데이터만 보낸다. 조직 초대를 수락하면 서버가 활성 조직 쿠키를 바꾸므로 페이지를 새로 열어 이전 조직 상태를 정리한다. [경로 이름](../../frontend/src/components/layout/breadcrumb-nav.tsx) · [초대 토큰 처리](../../frontend/src/features/company-settings/components/company-invite-dialog.tsx) · [키 교체 후 수락](../../backend/tests/authz/test_org_invitation_accept_api.py) · [조직 수락 후 전환](../../frontend/src/lib/hooks/use-invitation-accept.ts)

개인 회사 가입은 회사별 저장 공간과 제한을 분리하는 다중 테넌트 설치에서만 허용한다. 가입 직후 요청부터 불가능해지는 기본 한도는 설치 시작 시 거부한다. 활성 구성원이 소유자뿐이면 관리 화면을 간소화한다. 직접 열 수 있는 경로에도 같은 권한 검사를 적용한다. [개인 회사 가입 조건](../../backend/tests/authz/test_personal_tenant_registration.py) · [단일 소유자 화면](../../frontend/src/features/organizations/lib/solo-workspace.ts)

### 조직 전환 중인 화면과 요청

활성 조직을 바꾸기 전에 미저장 초안을 확인하고 이전 요청을 중단한다. 먼저 이전 조직 화면을 내려 쿼리 관찰자가 재조회를 시작하지 못하게 한 뒤 검색 결과, 브라우저 저장값, 화면 상태를 비운다. 로그인 세션과 자신의 조직 목록은 유지한다. 대상 경로가 준비된 뒤 새 화면을 열며 이동이 끝나지 않으면 대상 주소를 다시 연다. 조직별 페이지는 초안과 페이지 커서도 새로 시작한다. API 이미지와 다운로드는 최초 요청과 같은 조직 세대에 묶인 클라이언트로 읽고 외부 이미지는 브라우저가 직접 읽는다. 인증 갱신 후 재시도, 스트림 재개, 오프라인 설정 저장도 최초 조직이 여전히 활성일 때만 진행한다. [조직 전환 순서](../../frontend/tests/components/layout/org-switch-reset.test.tsx) · [요청 취소와 재시도](../../packages/room-client/src/api-client.ts) · [오프라인 설정 저장](../../frontend/src/lib/hooks/use-memory.ts) · [이미지 요청](../../frontend/src/components/chat/chat-image.tsx)

### 버전이 있는 관리 설정과 전체 교체

설정 편집을 시작하면 그 설정의 회사 또는 조직 버전을 보관해 UTC ETag로 돌려보낸다. 백그라운드 조회가 새 버전을 받았다는 이유로 이전 초안이 그 버전을 덮어쓸 수는 없다. 저장하면 같은 범위의 설정과 버전을 다시 읽고 충돌 안내는 폼이 바뀐 뒤에도 유지한다. 권한 교체는 한 주체의 모든 페이지가 도착한 뒤에만 저장을 허용해 다음 페이지의 역할이나 기능이 지워지지 않게 한다. 보관 정책 전체를 보낼 때는 기억 보관 기간의 상속값도 유지하고, 기간을 줄일 때는 서버가 계산한 영향을 확인한다. [예산 초안](../../frontend/src/features/organizations/components/member-budget-form.tsx) · [설정 버전](../../frontend/src/lib/api/org-governance.ts) · [주체별 전체 조회](../../frontend/src/lib/hooks/use-organizations.ts) · [보관 기간](../../frontend/src/features/organizations/components/org-retention-section.tsx)

카탈로그는 플랫폼, 회사, 조직 순으로 범위를 좁힌다. 회사는 자체 모델은 편집할 수 있지만 플랫폼 모델은 제공할 조직만 정한다. 조직 소유 행이 없는 플랫폼 스킬은 조직별 배포 관계인 allowed_org로 열람과 사용을 허가한다. 조직의 비활성화 목록을 교체할 때는 회사가 차단한 항목의 조직 설정도 보존해, 회사가 나중에 허용해도 조직의 결정이 유지되게 한다. 차단 전에는 의존하는 에이전트 목록을 확인한다. 이미지 설명 정책은 관리자가 확인한 모델의 전송 대상과 비용 정보에 묶고 카탈로그에서 목적지가 바뀌면 다시 선택하게 한다. [회사 카탈로그](../../frontend/src/features/company-settings/components/company-catalog-policy-tab.tsx) · [조직 설정 교체](../../frontend/src/features/organizations/lib/catalog-overrides.ts) · [이미지 설명 정책](../../frontend/src/features/organizations/components/org-image-policy-section.tsx) · [플랫폼 스킬 배포](../../backend/tests/authz/test_skill_routes_lifecycle.py)

회사는 도구·서버 종류별 등록 자격과 관리자 검토 여부, 공유 제한을 따로 정한다. 등록 권한 정책은 회사 설정과 버전을 공유하고 개별 도구 정책은 해당 리소스에서 갱신한다. 등록 심사에 올라온 원격 설명은 일반 텍스트로만 표시한다. 승인 전에 새 연결이나 실행에 쓰지 않되 기존 연결은 사용자가 제거할 수 있도록 남긴다. 서버 소유자만 사용할 수 있는 레거시 경로에서는 소유자 소속 팀의 차단 정책을 확인한다. [등록 규칙](../../frontend/src/lib/types/guardrails.ts) · [심사 화면](../../frontend/src/app/approvals/_components/registration-request-card.tsx) · [기존 연결 처리](../../frontend/tests/unit/tools/attachable.test.ts) · [레거시 실행 차단](../../backend/tests/test_registration_review.py)

### 구성원 퇴장과 룸 재가입

퇴장 확인창을 열 때마다 서버에서 소유 리소스와 가능한 조치를 다시 읽는다. 보관한 에이전트는 기존 소유자에게 남기고 보관한 룸은 양도해야 한다. 개인 계정과 의존 리소스는 허용된 삭제·양도 조건이 다르므로 모든 활성 자원의 처리 방법이 정해져야 제거할 수 있다. 처리 성공과 버전 충돌 뒤에는 미리보기를 갱신한다. SSO로 돌아온 사용자의 기존 직접 룸 공유는 보존하지만 현재 매핑에서 조직 접근이 성립한 뒤에만 룸 멤버십으로 반영한다. [자원별 처리](../../frontend/src/features/organizations/components/member-removal/removal-plan.ts) · [보관 자원 구분](../../frontend/src/lib/types/member-exit.ts) · [미리보기 갱신](../../frontend/src/lib/hooks/use-member-exit.ts) · [SSO 재가입](../../backend/tests/integration/test_room_sso_membership_rls.py)

### 실행 상태와 연결 정보의 공개 범위

실행 권한이 하위 리소스의 열람 권한까지 보장하지 않는다. 준비 상태 조회는 같은 시점에 요청한 에이전트 ID를 서버 한도 안에서 묶고, 응답에서 빠진 에이전트에는 상태를 추정하지 않는다. 열람할 수 없는 자원은 식별자를 숨기고 제외 종류·사유별 개수만 보여 준다. 상태 알림은 대화와 실행별로 닫힘을 기억해 재생된 이벤트가 다시 열지 않도록 한다. 현재 화면과 일치하는 구조화된 준비 오류만 상태 패널을 열고, 예약 실행의 정책 중단 사유도 알려진 코드 또는 그 코드의 구형 형식만 표시한다. 작업 카드의 진행 정보는 도구 이름과 답변까지만 전달한다. 알림을 열 때도 현재 조직과 수신자가 접근할 수 있는 목적지와 자격증명을 다시 판단한다. [준비 상태 일괄 조회](../../frontend/src/lib/api/readiness-summary-batcher.ts) · [준비 오류](../../frontend/src/lib/chat/agent-not-ready-signal.ts) · [연결 중단 표시](../../backend/app/authz/broken_links.py) · [알림 목적지](../../frontend/src/lib/types/notification.ts)

대화 산출물은 현재 볼 수 있는 원본에서 읽는다. 공개 링크는 발급자와 대화 소유자가 다를 수 있어 링크의 회사와 대화 소유자 범위를 사용하며, 그 대화에서 공개한 메시지만 제공한다. 하위 작업 결과와 받은편지함 카드는 승인된 부모와 정확한 자식 실행 이력, 현재 위임 관계를 확인한다. 빠른 대화 조회 조건에는 이 관계가 없어 전체 권한 검사를 사용한다. 룸 접근은 별도로 확인하므로 룸 오류가 개인 카드를 숨기거나 일반 감사 화면에 룸 상세를 공개하지 않는다. 재조회가 실패하면 캐시된 성공 결과도 더는 표시 근거로 쓰지 않는다. [산출물 권한](../../backend/app/authz/artifact_scope.py) · [공개 링크의 주체](../../backend/tests/authz/test_i06_request_scopes.py) · [하위 작업 카드](../../backend/app/approvals/independent_visibility.py) · [조회 오류 뒤 캐시](../../frontend/src/lib/hooks/__tests__/use-child-tasks.test.tsx)

### 실행 주체와 권한 검사의 시점

부모의 작업 위임과 자식이 쓰는 기능은 각각의 실행 주체로 허가한다. SDK가 제공하는 암시적 기본 자식만 부모 신원을 이어받는다. 신원 모드가 없던 시기의 저장된 참여자 계정은 기존 실행 재개 확인에서만 인정한다. 트리거 변경은 연결된 에이전트의 현재 실행 권한을 다시 확인하고, 과거 실행 목록을 읽는 데에는 새 실행 권한을 요구하지 않는다. 예약 대화 생성 중 ORM 관계를 다시 읽더라도 트리거에 기록된 실행자와 조직을 사용한다. 룸에서는 권한 판정용 ORM 객체를 실행 그래프와 별도로 읽어 서로의 로딩 상태를 바꾸지 않는다. 뉴스 연결과 중단은 원래 실행에 묶고 만료 후 재연결도 룸 잠금 안에서 현재 자격증명과 정책을 확인한다. [부모와 자식의 권한](../../backend/app/agent_runtime/room_actor_access.py) · [저장된 참여자](../../backend/app/authz/child_task_authorization.py) · [룸 연결 확인](../../backend/app/agent_runtime/room_news_access.py) · [예약 실행 범위](../../backend/tests/test_chat_integration.py)

다른 사용자의 에이전트는 호출자의 실행 권한으로, 공유 스킬은 회사·조직 안의 DB 후보를 좁힌 뒤 권한을 확인한다. 소유자의 비공개 접근과 보관 권한은 DB에서 확인해 튜플 서비스 장애에도 유지한다. 상태 점검과 부여한 권한의 삭제는 경로에 적힌 대표 종류만 보지 않고 실제 대상의 종류로 권한을 고른다. 시각·실행 출처·사용자 IP는 매 권한 질의에 전달하고, 배치의 같은 판정은 그 호출 안에서만 공유해 모델이나 조건이 다른 요청에 재사용하지 않는다. Agent API는 배포·모델 판정을 먼저 얻은 후 게이트웨이 잠금 안에서 재사용해 외부 서비스를 기다리며 실행 잠금을 붙들지 않는다. [DB 후보 판정](../../backend/tests/authz/test_matrix_catalog.py) · [동적 대상 종류](../../backend/tests/authz/test_matrix_policy_model.py) · [배치 판정 수명](../../backend/tests/authz/test_room_model_batch.py) · [Agent API 잠금 경계](../../backend/tests/authz/test_d06_runtime_key_routes.py)

### 실행과 보관이 만날 때의 잠금 순서

대화 읽음 처리·수정·삭제와 공유 해제는 감사 기록의 외래 키 검사에 필요한 조직 키를 대화 행보다 먼저 잠근다. 대화 행을 먼저 잠그면 조직을 이미 잠근 에이전트 보관 요청과 서로 기다릴 수 있다. 조직 키에는 `FOR KEY SHARE`를 사용해 다른 대화의 감사 기록을 동시에 저장할 수 있게 한다. [읽음 처리와 에이전트 보관의 동시 실행 테스트](../../backend/tests/integration/test_agent_deletion_lifecycle.py)

에이전트 보관과 실행·대기열 복구는 먼저 영향을 받는 조직과 필요한 룸·부모·멤버 행을 잠근 뒤 실행 생명주기 행을 잠근다. 보관은 이어서 에이전트, 대화, 트리거 순으로 처리해 위임을 회수할 때 역순으로 조직 잠금을 기다리지 않는다. 대화 감사 기록은 실행 잠금에 앞서 회사 키를 공유 잠금으로 확보해 여러 감사 기록이 병행될 수 있게 한다. 활성화가 롤백된 틈에 보관 처리와 워커가 겹치면 먼저 기록한 종료 사유를 보존하고 발송을 중단한다. 작업 발급의 세이브포인트로 앞선 실행 증명이 끝나면 회사 용량 잠금을 다시 잡은 뒤 실행 자리를 배정한다. 알림은 건마다 트랜잭션을 끝내 이전 전달의 잠금이 다음 수신자 권한 검사까지 이어지지 않게 한다. [실행 잠금](../../backend/app/authz/agent_execution_scope.py) · [에이전트 보관](../../backend/tests/integration/test_agent_deletion_lifecycle.py) · [롤백과 보관 경쟁](../../backend/tests/authz/test_task10_chat_integration.py) · [회사별 실행 자리](../../backend/tests/test_async_task_turns.py)

### 회사의 사용량과 감사 귀속

비용은 실행 조직의 실제 요청자에게 귀속한다. 채팅 호출자, 트리거 소유자, API 키 소유자가 서로 다를 수 있다. 일 단위 UTC 원장과 월 한도를 맞추기 위해 회사 현지 월초 뒤 처음 시작하는 UTC 일자에 월을 전환한다. 모든 한도가 80% 미만이면 조회를 10초 재사용하고 하나라도 그 이상이면 매번 원장을 조회한다. 감사 이벤트는 확인한 대상의 조직을 기록한다. 대상이 사라졌거나 조직 메타데이터가 회사와 일치하지 않으면 세션 조직이나 타사 조직으로 빈자리를 채우지 않는다. [사용량 주체](../../backend/tests/authz/test_f14_run_attribution.py) · [월 경계](../../backend/tests/authz/test_h06_period.py) · [한도 캐시](../../backend/tests/authz/test_h06_run_gate.py) · [감사 귀속](../../backend/tests/authz/test_h03_audit_attribution.py)

### RLS 연결·카탈로그·삭제 범위

조직 선택 전 identity scope는 계정 게이트웨이의 자기 멤버십 등 지정된 조회에서만 연다. 마이그레이션은 설치 역할로 수행하고 앱과 워커는 소유자가 아닌 역할로 트랜잭션마다 회사 범위를 설정한다. 반환된 풀 연결의 빈 설정은 UUID로 바꾸기 전에 미설정으로 처리한다. 빈 룸 테이블은 정책이 없어도 조회가 비어 있으므로 정책 카탈로그와 실제 데이터 요청을 함께 검증한다. 프로세스 공용 LISTEN 연결은 재조회할 키만 수신하며 테이블은 범위가 설정된 세션에서 읽는다. 회사가 없는 행 중 검토된 플랫폼 카탈로그만 회사에 공개한다. 플랫폼 MCP의 생성자 FK는 이력으로 유지하며 시스템 여부와 회사·조직 범위로 플랫폼 항목을 구분한다. 가입·회사 요청은 자기 outbox 행을 넣고, 큐 조회와 정리는 플랫폼 처리기가 맡는다. [계정 게이트웨이](../../backend/tests/authz/test_i06_identity_scope.py) · [풀 재사용](../../scripts/p0/rls_counter.py) · [룸 정책 검증](../../scripts/rooms_verify/work_rls.py) · [카탈로그와 outbox](../../backend/tests/authz/test_i06_rls_manifest.py)

회사를 삭제할 때는 룸 바인딩의 복합 키 전체로 그 회사의 대화를 찾는다. 여러 회사가 같은 source 값을 쓰므로 일부 열만 일치하는 바인딩을 정리하면 다른 회사의 참조까지 영향을 받는다. [회사 삭제 검증](../../backend/tests/authz/test_i07_tenant_purge.py)

### 체크포인트를 열 수 있는 실행과 정리 작업

사용자 요청이 지정한 대화의 기본 체크포인터는 대화 접근 검사를 통과한 뒤에 얻는다. 실행 준비와 스트림은 이미 허가된 스레드의 체크포인터를 사용하고, 풀은 해당 실행이 소유한 리스를 감싼다. 워커는 실행의 회사·조직에서 대화 행을 잠근 뒤 그 대화의 첨부 확정, 메시지 기준선 조회, 분기 갱신을 수행한다. 에이전트 삭제 뒤에는 원래 대화 게이트로 다시 확인할 수 없으므로, 삭제 권한을 확인한 에이전트의 대화 집합 또는 회사·조직을 검증한 삭제 영수증에 속한 체크포인트만 정리한다. [준비·스트림](../../backend/app/agent_runtime/langgraph_pending_inputs.py) · [워커의 대화 범위](../../backend/app/services/conversation_run_delivery.py) · [대화 체크포인터](../../backend/app/agent_runtime/conversation_checkpointer.py) · [삭제 후 정리](../../backend/app/services/agent_purge_cleanup.py)
