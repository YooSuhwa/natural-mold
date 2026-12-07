import os
from pathlib import Path
from typing import Final, Literal
from uuid import UUID

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.authz.config import AuthzSettings
from app.chat_gateway_origin import HttpOrigin, StreamRetryProvider


class Settings(AuthzSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    # Runtime mode. ``production`` triggers strict boot-time validation
    # of auth/cookie/CORS/secret settings (see app.security.production_check).
    # Default ``dev`` only warns so the local workflow stays frictionless.
    app_env: Literal["dev", "production"] = "dev"

    # Database
    database_url: str = "postgresql+asyncpg://moldy:moldy@localhost:5432/moldy"
    database_url_sync: str = "postgresql://moldy:moldy@localhost:5432/moldy"
    # LangGraph checkpointer pool (psycopg AsyncConnectionPool) is shared by
    # every stream write AND read poll — max 10 serialized unrelated requests
    # under concurrent slow runs (documented in CLAUDE.md), so warm 2 / cap 20.
    checkpointer_pool_min_size: int = 2
    checkpointer_pool_max_size: int = 20
    # SQLAlchemy engine pool (BE-P7). Library defaults were 5+10 with no
    # recycle; managed Postgres drops idle connections, so recycle at 30min.
    # Applied only for postgresql URLs (sqlite pools reject these knobs).
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_timeout: int = 30
    db_pool_recycle: int = 1800

    # LLM API Keys
    openai_api_key: str = ""
    openai_prompt_cache_org_ids: frozenset[UUID] = frozenset()
    anthropic_api_key: str = ""
    google_api_key: str = ""
    # The family switch arms bounded attempts. In-band frame retries also require an exact origin.
    chat_stream_retry_providers: frozenset[StreamRetryProvider] = frozenset()
    chat_stream_retry_origins: dict[StreamRetryProvider, frozenset[HttpOrigin]] = Field(
        default_factory=dict
    )

    # Naver Open API
    naver_client_id: str = ""
    naver_client_secret: str = ""

    # Google Custom Search
    google_cse_id: str = ""

    # Tavily Search (hosted backend key for Deep Research)
    tavily_api_key: str = ""

    # Google Chat Webhook
    google_chat_webhook_url: str = ""

    # Google Workspace OAuth2 (Gmail, Calendar)
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    google_oauth_refresh_token: str = ""

    # Encryption key for API keys in DB (Fernet — legacy, removed in M5)
    encryption_key: str = ""

    # Cipher V2 — comma-separated 64-char hex keys. First is active.
    # Boot fails if empty (see app/security/key_provider.py).
    encryption_keys: str = ""

    # External Secrets (Vault)
    external_secrets_enabled: bool = False
    vault_url: str = ""
    vault_token: str = ""
    vault_kv_mount: str = "secret"

    # Credential rotation cron (APScheduler crontab format; default: weekly Sun 03:00)
    credential_rotation_cron: str = "0 3 * * 0"
    # Retry/fencing cadence for the PostgreSQL scheduler leader lease.
    scheduler_leadership_poll_seconds: float = 5.0

    # Daily health check sweep (APScheduler crontab format; default: 04:00 UTC)
    health_check_cron: str = "0 4 * * *"
    health_check_concurrency: int = 4
    # Daily refresh-token GC (APScheduler crontab; default: 05:00 UTC).
    # Deletes ``refresh_tokens`` rows whose ``expires_at`` is older than the
    # retention window — keeps replay history available for that window so
    # a barely-expired hash still classifies correctly. ADR-016 §4.2.
    refresh_token_gc_cron: str = "0 5 * * *"  # noqa: S105 — cron schedule; field name merely contains "token"
    refresh_token_gc_retention_days: int = 1
    # Orphan draft-conversation GC (APScheduler crontab; default: hourly :15).
    # ``POST .../conversations/draft`` creates ``source="draft"`` rows that only
    # become ``"ui"`` once the user sends a first message (promotion). A draft
    # abandoned before sending is invisible to the UI (which lists ``source=="ui"``)
    # and never deleted, so empty drafts accumulate. This job removes drafts that
    # are BOTH older than the retention window AND have no recorded messages.
    draft_conversation_gc_cron: str = "15 * * * *"
    draft_conversation_gc_retention_hours: int = 24
    # E-08 daily per-company retention sweep (plan 6.2, 10.7, 14.1). Off by default so
    # an upgrade never starts deleting conversations, trashed agents, removed members'
    # data or company audit rows until an operator turns it on.
    retention_sweep_enabled: bool = False
    retention_sweep_cron: str = "20 3 * * *"
    # I-07 company deletion (plan S04): grace period, export link lifetime and the daily
    # leader purge job. The purge job is off by default; schedule/cancel work regardless.
    tenant_deletion_grace_days: int = 30
    tenant_export_ttl_days: int = 7
    tenant_purge_enabled: bool = False
    tenant_purge_cron: str = "40 3 * * *"
    tenant_export_stale_minutes: int = 120
    tenant_export_gc_cron: str = "55 * * * *"
    # Skill draft workspace GC (APScheduler crontab; default: hourly :45).
    # ``data/skill-drafts/<session_id>/`` dirs are deleted by SESSION STATE,
    # not mtime (spec AD-2): active/confirming sessions are preserved
    # indefinitely (resumable after browser close); only completed/abandoned
    # sessions past the retention window are swept. Orphan dirs without a
    # session row (crashed start flows) fall back to mtime.
    skill_draft_gc_cron: str = "45 * * * *"
    skill_draft_gc_retention_hours: int = 24
    # 비완료 v2 빌더 세션(워크스페이스 보유)이 이 일수 동안 미활동이면 abandoned로
    # 전이해 워크스페이스를 회수한다 — 없으면 이탈 세션이 영구 누수한다 (R2).
    skill_draft_abandon_days: int = 14
    # Orphan attachment GC (APScheduler crontab; default: hourly :30).
    # ``POST /api/uploads`` creates ``message_attachments`` rows with
    # ``message_id IS NULL``; turn finalize stamps the message id once the
    # upload is actually sent (M1). A row still NULL past the retention window
    # was staged in the composer but never sent — invisible to every read path
    # and never cleaned up. This job deletes the row and its on-disk blob.
    orphan_attachment_gc_cron: str = "30 * * * *"
    orphan_attachment_gc_retention_hours: int = 24
    # Model catalog refresh (APScheduler crontab format; default: every 6 hours)
    catalog_update_cron: str = "0 */6 * * *"
    # Retention window for ``health_check_history`` rows; the daily health check
    # sweep deletes older rows after probing.
    health_check_history_retention_days: int = 90

    # MCP
    mcp_connection_timeout: int = 10
    mcp_read_only_trusted_origins: frozenset[HttpOrigin] = frozenset()
    tool_call_timeout: int = 30
    # Interval (minutes) for the lightweight per-server health polling job
    # registered by ``scheduler.register_mcp_health_job``.
    mcp_health_check_interval_minutes: int = 5

    # ADR-018 — single root for all on-disk data. ``skills.storage_path`` and
    # ``marketplace_versions.storage_path`` store paths *relative to this root*
    # so they remain portable across worktrees and deploy targets. All other
    # ``*_dir`` settings default to subdirectories under this root.
    data_root: str = "./data"

    # Skill package uploads. Keep this above the embedded evals/evals.json cap
    # so image/reference assets can travel with portable .skill archives.
    skill_storage_dir: str = "./data/skills"
    skill_max_package_bytes: int = 52428800
    skill_max_package_files: int = 1000
    # Skills (JavaScript package runner). Skill scripts run without a shell;
    # this only points the subprocess runner at a Node binary and shared
    # dependency directory for built-in document-generation skills.
    skill_node_binary: str = "node"
    skill_node_modules_dir: str = "./skill-node/node_modules"
    # Isolated skill execution (docs/design-docs/skill-sandbox-docker.md). When on,
    # every ``execute_in_skill`` call runs in its own OpenSandbox sandbox that is
    # deleted afterwards; there is no fallback to the host when the server fails.
    skill_sandbox_enabled: bool = False
    skill_sandbox_domain: str = "127.0.0.1:18080"
    skill_sandbox_api_key: str = ""
    # Reach execd through the server, for a backend that cannot reach the ports the
    # server publishes on its host (the backend running in a container).
    skill_sandbox_use_server_proxy: bool = False
    skill_sandbox_image: str = "python:3.12-slim"
    skill_sandbox_cpu: str = "1"
    skill_sandbox_memory: str = "512Mi"
    # Domains every ``requires_network`` skill may reach besides its own
    # ``execution_profile.network_domains`` (comma separated, ``*.`` wildcards).
    skill_sandbox_allowed_domains: str = ""
    # Goal-scoped workspaces require organization consent and a measured,
    # operator-provisioned comparison for this exact deployment and skill.
    goal_sandbox_enabled: bool = False
    goal_sandbox_evidence_path: Path | None = None
    goal_sandbox_idle_seconds: int = Field(default=600, ge=15)
    goal_sandbox_retention_seconds: int = Field(default=1_800, ge=60)
    # Guardrail Korean model pack (docker/pii-detector). An empty URL, or the
    # service failing, falls back to the Korean rules pack.
    guardrail_pii_model_url: str = ""
    guardrail_pii_model_api_key: str = ""
    guardrail_pii_model_timeout_seconds: float = 15.0
    # Built-in guardrail template for companies without a saved guardrail policy
    # (app/guardrails/rules.py: kr-default, kr-natural, kr-strict, common-basic, kr-observe).
    # Empty: only agents that chose a template. An unknown name fails the run.
    guardrail_default_template: str = ""
    # Opt-in transport ceiling during rollout. Count the wire envelope, including SDK extensions.
    conversation_gate_ag_ui_max_bytes: int | None = Field(default=None, ge=1)
    conversation_gate_web_enabled: bool = False
    conversation_gate_room_text_enabled: bool = False
    # Generic background jobs (app/jobs): the separate worker process's parallel jobs and
    # how often an idle worker looks for due jobs.
    jobs_worker_concurrency: int = 2
    # Chat, trigger and Agent API runs go to a worker serving their job type. The API
    # executes them locally when no matching worker is alive or the operator selects "api".
    chat_run_execution: Literal["api", "worker"] = "worker"
    chat_run_worker_concurrency: int = Field(default=4, ge=1)
    # How long a worker's claim on a run lasts without a renewal (renewed every third).
    chat_run_job_lease_seconds: int = Field(default=90, ge=30)
    # How long a blocking Agent API call waits for a run that a worker executes. Past it
    # the call answers with the run as it stands and the caller reads GET /runs/{id}.
    agent_api_wait_seconds: int = Field(default=300, ge=1)
    jobs_poll_seconds: float = 2.0

    skill_evaluation_enabled: bool = True
    skill_evaluation_max_concurrent: int = 1
    skill_evaluation_queue_max_size: int = 20
    # Per-run floor. The effective run timeout scales UP with the case count ×
    # per-case model calls (llm-2 makes up to 3/case) so a legal multi-case set
    # isn't killed mid-run by a fixed cap, bounded by ``_max_seconds`` so a
    # pathological set can't hold a worker slot indefinitely.
    skill_evaluation_run_timeout_seconds: int = 180
    skill_evaluation_run_timeout_max_seconds: int = 1800
    skill_evaluation_case_timeout_seconds: int = 60

    # ADR-017 Slice F — k-skill upstream import (super_user CLI only).
    # ``k_skill_sync_dir`` is the local git working tree the importer
    # ``git clone`` / ``git fetch`` mirrors into; ``k_skill_builtin_storage_dir``
    # is where successfully imported package directories land (used as
    # ``MarketplaceVersion.storage_path`` for ``is_system=True`` items).
    # Both paths are local-only — no remote write back to upstream.
    k_skill_upstream_url: str = "https://github.com/NomaDamas/k-skill.git"
    k_skill_upstream_ref: str = "main"
    k_skill_sync_dir: str = "./data/upstreams/k-skill"
    k_skill_builtin_storage_dir: str = "./data/marketplace/k-skill"

    # Conversation outputs
    conversation_output_dir: str = "./data/conversations"

    # Chat message uploads (P1-7 attachments). Files served via
    # /api/uploads/{id}; max bytes default 20 MiB.
    upload_dir: str = "./data/uploads"
    upload_max_bytes: int = 20 * 1024 * 1024

    # Agent/runtime generated artifacts. The first integrated release uses
    # local disk; S3/MinIO can be added behind the storage backend without
    # changing API URLs.
    artifact_storage_backend: Literal["local", "s3"] = "local"
    artifact_storage_dir: str = "./data/artifacts"
    artifact_max_bytes: int = 100 * 1024 * 1024
    artifact_max_files_per_run: int = 100
    artifact_preview_max_text_bytes: int = 1 * 1024 * 1024
    artifact_s3_endpoint_url: str = ""
    artifact_s3_bucket: str = ""
    artifact_s3_access_key_id: str = ""
    artifact_s3_secret_access_key: str = ""

    # Object storage for new file kinds (app/storage/object_store.py, plan §11.6). "local":
    # files under storage_local_root (single server). "s3": an S3-compatible bucket shared
    # by every backend and worker (the bundled SeaweedFS of the `s3` Compose profile, or the
    # company's own). The ARTIFACT_S3_* names are read as aliases.
    storage_backend: Literal["local", "s3"] = "local"
    storage_local_root: str = "./data/objects"
    storage_s3_endpoint_url: str = Field(
        default="",
        validation_alias=AliasChoices("STORAGE_S3_ENDPOINT_URL", "ARTIFACT_S3_ENDPOINT_URL"),
    )
    storage_s3_bucket: str = Field(
        default="", validation_alias=AliasChoices("STORAGE_S3_BUCKET", "ARTIFACT_S3_BUCKET")
    )
    storage_s3_access_key_id: str = Field(
        default="",
        validation_alias=AliasChoices("STORAGE_S3_ACCESS_KEY_ID", "ARTIFACT_S3_ACCESS_KEY_ID"),
    )
    storage_s3_secret_access_key: str = Field(
        default="",
        validation_alias=AliasChoices(
            "STORAGE_S3_SECRET_ACCESS_KEY", "ARTIFACT_S3_SECRET_ACCESS_KEY"
        ),
    )
    storage_s3_region: str = "us-east-1"
    # Path-style addressing (bucket in the path): SeaweedFS, Ceph RGW and most on-premise
    # stores need it.
    storage_s3_path_style: bool = True
    # "AES256" or "aws:kms" where the store supports server-side encryption; empty: off.
    storage_s3_server_side_encryption: str = ""
    # Create the bucket at the first health check (the bundled server starts empty).
    storage_s3_create_bucket: bool = False

    # Korean text analysis (plan 15, 5.4-11): OpenSearch with the analysis-nori plugin,
    # used only to analyze text (the memory index stays in Postgres). Empty URL, a failure
    # or a reply slower than the limit: the particle and ending suffix list instead.
    opensearch_url: str = ""
    opensearch_username: str = ""
    opensearch_password: str = ""
    korean_analyze_timeout_ms: int = 50
    # Memory recall (plan 15, 5.4-5.5): how long one query embedding may take, and the
    # recall database time limit. The vector width is the embedding model's (``models``).
    memory_embedding_timeout_seconds: float = 1.0
    memory_recall_statement_timeout_ms: int = 300
    # Operator-reviewed reports, one <tenant UUID>/<model UUID>.json per candidate.
    memory_recall_quality_dir: Path | None = None

    # Shared MCP runtime (mcp-runtime/, plan §7.3): its base URL inside the network and the
    # secret it shares with the backend for run tokens (never JWT_SECRET). Empty URL: off.
    mcp_runtime_url: str = ""
    mcp_runtime_token_secret: str = ""
    # Decision D10: when on, every connection to an external MCP server (agent calls,
    # MCP Apps, discovery, connection tests, the health poll) goes through the runtime's
    # gateway relay, and nothing connects to those servers directly. A gateway outage then
    # fails MCP calls; there is no direct fallback. Needs MCP_RUNTIME_URL and its secret.
    mcp_gateway_enabled: bool = False

    # Approval inbox (feature plan v2 순번 13, 17.2): how long a request waits for a
    # decision before it ends as rejected ("승인 만료"), and how early the decider hears
    # that it is about to expire.
    approval_ttl_minutes: int = Field(default=24 * 60, ge=5)
    approval_expiring_notice_minutes: int = Field(default=60, ge=1)
    # Schedule rules (17.3): the shortest repeat, and how many schedules one person may keep
    # in a company (a company's ``settings["schedules"]["max_per_user"]`` overrides it).
    trigger_min_interval_minutes: int = Field(default=15, ge=1)
    trigger_max_per_user: int = Field(default=20, ge=1)

    # Install profile (plan §11, decision D49): which services this installation is expected
    # to run. The operator's system status checks the components against it; it changes no
    # behaviour by itself. Resource budgets per profile are set after measurement.
    install_profile: Literal["minimal", "external_api", "gpu", "kubernetes", "airgapped"] = (
        "minimal"
    )

    # Builder / Assistant sub-agent model defaults (서비스 내부용)
    builder_model_provider: str = "anthropic"
    builder_model_name: str = "claude-sonnet-4-6"
    builder_fallback_provider: str = "openai"
    builder_fallback_name: str = "gpt-5.4"
    assistant_model_provider: str = "anthropic"
    assistant_model_name: str = "claude-sonnet-4-6"

    # 에이전트 생성 시 기본 모델 (사용자 에이전트용, DB Model.display_name 또는 provider:model_name)
    # 비어있으면 DB의 is_default 모델 → 첫 번째 모델 순서로 fallback
    default_agent_model: str = ""

    # Agent image generation (OpenRouter + Gemini Flash Image)
    openrouter_api_key: str = ""
    image_gen_base_url: str = "https://openrouter.ai/api/v1"
    image_gen_model: str = "google/gemini-3.1-flash-image-preview"
    agent_image_dir: str = "./data/agents"
    user_avatar_dir: str = "./data/users"

    # Rate limiting (slowapi). Public endpoints (/api/shares/{token}*) are
    # auth-free + walk LangGraph state, so cap per-IP throughput. Disable in
    # tests to avoid coupling timing to assertions.
    weekly_limit_writes_enabled: bool = False
    rate_limit_enabled: bool = True
    share_public_rate_limit: str = "60/minute"

    # Snapshot cache for public share GETs. Keyed by
    # ``(token, conversation.active_branch_checkpoint_id)`` — bumping the
    # active branch (new turn / fork) yields a new cache key automatically.
    share_snapshot_cache_ttl_s: float = 60.0
    share_snapshot_cache_max: int = 1024

    # Langfuse trace debugger POC. When unset, tracing auto-enables if the
    # public key, secret key, and base URL are configured. Set false to force
    # the message_events fallback even when credentials exist.
    langfuse_enabled: bool | None = None
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_base_url: str = ""
    langfuse_project: str = "moldy"
    langfuse_capture_input_output: bool = True
    langfuse_redaction_enabled: bool = True
    langfuse_sample_rate: float = 1.0

    # ----- ADR-016: multi-user auth -----
    # JWT signing secret. MUST be set in production (>= 32 bytes, random).
    # If empty in dev, ``app.auth.jwt`` generates an ephemeral key at import
    # time + emits a warning — tokens won't survive a process restart.
    jwt_secret: str = ""
    # HMAC signing secret for external Agent API key hashes. Production should
    # set this independently; dev falls back to JWT_SECRET for local ergonomics.
    api_key_hash_secret: str | None = None
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 30
    # Grace window after a refresh rotation during which a re-presented
    # (already-rotated) token is treated as a tab-race rather than a
    # replay attack — but only when the replacement is still active AND
    # the originating user-agent matches. Outside this window, or with
    # a UA mismatch, replay detection fires (mass-revoke). See
    # auth_service.rotate_refresh.
    refresh_rotation_grace_seconds: int = 10
    csrf_token_expire_minutes: int = 60
    cookie_name_access: str = "moldy_at"
    cookie_name_refresh: str = "moldy_rt"
    cookie_name_csrf: str = "moldy_csrf"
    # In dev (HTTP) cookies must NOT be Secure or browsers reject them.
    # Production deployments MUST set ``cookie_secure=true``.
    cookie_secure: bool = False
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    cookie_domain: str | None = None
    # First user signing up is granted ``is_super_user=true`` — convenient
    # for bootstrapping. Toggle off (``false``) immediately after the
    # operator account exists in production. See ADR-016 §8.4.
    allow_first_user_as_admin: bool = True

    # Local Playwright E2E bootstrap account. Disabled by default in code so
    # tests and production are not affected unless env explicitly opts in.
    e2e_seed_user_enabled: bool = False
    e2e_user_email: str = "playwright-e2e@moldy.dev"
    e2e_user_password: str = "correct horse battery staple 42"  # noqa: S105 — local E2E seed account; inert unless e2e_seed_user_enabled
    e2e_user_name: str = "E2E User"
    e2e_scripted_model_enabled: bool = False
    e2e_test_helpers_enabled: bool = False
    # E2E real-LLM provisioning (OpenAI-compatible, e.g. LiteLLM). When all three
    # are set, ``seed.e2e_llm`` creates a system credential + Model + System LLM
    # ``text_primary``/``text_fallback`` so the Builder/Assistant/subagent/chat
    # flows run against a real endpoint. Empty = keyless (scripted model only).
    e2e_llm_base_url: str = ""
    e2e_llm_api_key: str = ""
    e2e_llm_model: str = ""
    # Operator emergency stop for goals; who may use them is the ``chat.goals`` setting.
    conversation_goals_enabled: bool = True
    # Organizations enrolled before the ``chat.goals`` setting existed. They stay on until
    # their company or organization saves a choice. New enrollment uses the setting.
    conversation_goal_org_ids: frozenset[UUID] = frozenset()
    # Recover eligible ordinary runs from checkpoints with durable owner fencing.
    chat_run_recovery_enabled: bool = True
    chat_run_recovery_max_attempts: int = Field(default=2, ge=0)
    # How long an enrolled chat run (a direct API chat that holds a recovery owner) may
    # miss heartbeats before another API process takes it over, and how often the leader
    # looks for one. Every other run keeps ``chat_run_stale_after_seconds``; a run a
    # worker holds keeps its job lease.
    chat_run_recovery_stale_after_seconds: int = Field(default=75, ge=15)
    chat_run_recovery_sweep_interval_seconds: int = Field(default=15, ge=1)
    # Installation-wide emergency stops. The features are on for the installation; who may
    # use them is each company's and organization's choice on their settings screens
    # (``app.feature_settings``). Set one to false only to stop it everywhere.
    # Stops new notices to users that work they were not watching has ended. Notices
    # already queued are still delivered; work and its results are not affected.
    chat_work_notifications_enabled: bool = True
    # Stops new work that runs apart from the conversation that started it.
    independent_chat_jobs_enabled: bool = True
    chat_run_stale_after_seconds: int = 300
    chat_run_stale_sweep_interval_seconds: int = 60
    # Emergency stop for instructions sent to a running chat. Who may use them is the
    # ``chat.steer`` feature setting (company, then organization), not this flag.
    chat_steer_enabled: bool = True
    # Incident stop: retained Room history must also become inaccessible.
    projects_rooms_enabled: bool = True
    # Close the office experience everywhere while keeping the regular Rooms UI available.
    projects_rooms_office_enabled: bool = True
    rooms_evaluated_routing_profiles: dict[UUID, str] = Field(default_factory=dict)
    # Agents may put input into a conversation (a subagent's result, a parent's follow-up,
    # another conversation's request). Who may use the features is decided by their own
    # settings. Set it to false while servers of a version that cannot read these rows
    # are still running (a rolling upgrade), and as the emergency stop for new entries.
    inbox_agent_sources_enabled: bool = True
    # An instruction for the working run may carry attachments and resource references,
    # handled as a run's own input is. Off until every server runs a version that reads
    # them (``conversation_run_steers.attachment_ids``); an emergency stop afterwards.
    chat_steer_attachments_enabled: bool = False
    # Runs a conversation may start in a row without anything typed by its user.
    inbox_auto_run_limit: int = Field(default=5, ge=1)
    # What those runs may cost in a row (the model's estimated cost); 0 sets no ceiling.
    inbox_auto_run_cost_limit: float = Field(default=0, ge=0)
    # Auto-compaction marker (dev-plan-context-compaction-marker.md). When on, the
    # v3 stream suppresses deepagents summarization tokens (leak guard) and emits a
    # ``moldy.compaction`` side-channel event (running/done) so the chat UI can show
    # a transient "압축 중…" indicator + a permanent "이전 대화를 요약했어요" marker.
    # Off = legacy behavior (summarization tokens flow through, no marker).
    compaction_marker_enabled: bool = True
    # Write immutable original-message archives on standard chat roots. Prepared leases
    # only authorize run-local storage. Existing archive reads survive disabling writes.
    chat_archive_writes_enabled: bool = True
    child_tasks_enabled: bool = False
    # Parent Task 10 — opt-in gate for executing runs through a prepared lease
    # (materialize under the canonical locks, then dispatch the frozen graph).
    # Off = every entry keeps the legacy ``_prepare_agent`` path.
    prepared_run_lease_enabled: bool = False
    # Selected-MCP discovery runs inside the materialization transaction while the
    # canonical locks are held, so archive/suspension/stop wait at most the total
    # bound (plus the short lock transaction). Keep both small.
    prepared_mcp_discovery_server_timeout_seconds: float = 3.0
    prepared_mcp_discovery_total_timeout_seconds: float = 5.0
    # F-15 (plan 11.4.1): public Moldy base URL that remote authorization
    # servers can reach. When set, Moldy serves a Client ID Metadata Document at
    # ``{base}/.well-known/oauth-client/{deployment}`` and prefers it over
    # pre-registration / DCR. Empty (default) = closed network, CIMD off.
    mcp_oauth_client_metadata_base_url: str = ""
    mcp_oauth_client_deployment: str = "default"

    # CORS allowed origins. Comma-separated origins, e.g.
    # "https://moldy.dev,https://staging.moldy.dev". Default permits the
    # local dev frontend (Next 16 on :3000). ``allow_credentials=true`` is
    # required for HttpOnly cookie auth so wildcard ("*") is rejected.
    cors_allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_allowed_origins.split(",") if o.strip()]


_LANE_PATH_DEFAULTS: Final[dict[str, str]] = {
    "data_root": "backend/data",
    "skill_storage_dir": "backend/data/skills",
    "k_skill_sync_dir": "backend/data/upstreams/k-skill",
    "k_skill_builtin_storage_dir": "backend/data/marketplace/k-skill",
    "conversation_output_dir": "backend/data/conversations",
    "upload_dir": "backend/data/uploads",
    "artifact_storage_dir": "backend/data/artifacts",
    "agent_image_dir": "backend/data/agents",
    "user_avatar_dir": "backend/data/users",
    "storage_local_root": "backend/data/objects",
}


def _settings_from_env_file(env_file: str | None) -> Settings:
    """Bridge Pydantic Settings' runtime-only private env-file keyword."""
    configured = Settings.__new__(Settings)
    BaseSettings.__init__(configured, _env_file=env_file)
    return configured


def _load_settings() -> Settings:
    """Load process settings, applying the explicit test-runner isolation contract."""
    env_file = None if os.environ.get("MOLDY_DISABLE_ENV_FILE") == "true" else ".env"
    configured = _settings_from_env_file(env_file)
    raw_run_root = os.environ.get("MOLDY_TEST_RUN_ROOT")
    if raw_run_root is None:
        return configured
    run_root = Path(raw_run_root)
    if not run_root.is_absolute():
        raise RuntimeError("MOLDY_TEST_RUN_ROOT must be absolute")
    resolved_root = run_root.resolve()
    for field_name, relative_default in _LANE_PATH_DEFAULTS.items():
        raw_value = (
            getattr(configured, field_name)
            if field_name in configured.model_fields_set
            else relative_default
        )
        raw_candidate = Path(raw_value)
        candidate = (
            raw_candidate if raw_candidate.is_absolute() else resolved_root / raw_candidate
        ).resolve()
        if not candidate.is_relative_to(resolved_root):
            raise RuntimeError(
                f"lane-owned path {field_name} must remain beneath MOLDY_TEST_RUN_ROOT"
            )
        setattr(configured, field_name, str(candidate))
    return configured


settings = _load_settings()
