import hashlib
import json
import os
import re
from decimal import Decimal
from pathlib import Path
from typing import Final, Literal
from uuid import UUID

from pydantic import AliasChoices, Field, PrivateAttr, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.authz.config import AuthzSettings
from app.chat_gateway_origin import HttpOrigin, StreamRetryProvider, gateway_origin

_COMPOSE_IMAGE = Path("/run/moldy-sandbox/image-id")
_BUNDLED_EVIDENCE = Path("/etc/moldy/workspace/approved.json")


def _local_inspector_image(data: dict) -> str:
    if data.get("app_env") != "dev":
        return ""
    pin = Path(__file__).resolve().parents[2] / "docker/skill-inspector/local-image.id"
    try:
        image = pin.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return ""
    return image if re.fullmatch(r"sha256:[a-f0-9]{64}", image) else ""


def _local_text_editor(frontend: Path) -> bool:
    try:
        pin = json.loads((frontend / "src/lib/api/text-engine.json").read_bytes())
        script = frontend / "public/document-engines" / pin["build"] / "text.js"
        return (
            not script.is_symlink()
            and pin["build"] == "text-0.14.625-1"
            and hashlib.sha256(script.read_bytes()).hexdigest() == pin["script"]
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


class Settings(AuthzSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    def __repr_args__(self):
        return (("app_env", self.app_env), ("deployment_mode", self.deployment_mode))

    app_env: Literal["dev", "production"] = "dev"

    database_url: str = "postgresql+asyncpg://moldy:moldy@localhost:5432/moldy"
    database_url_sync: str = "postgresql://moldy:moldy@localhost:5432/moldy"
    checkpointer_pool_min_size: int = 2
    checkpointer_pool_max_size: int = 20
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_timeout: int = 30
    db_pool_recycle: int = 1800

    execution_contract_mode: Literal["off", "observe", "enforce"] = "enforce"
    execution_contract_trials: dict[UUID, list[UUID]] | None = None
    execution_contract_worker_version: int = 1
    skill_policy_mode: Literal["legacy", "compare", "enforce"] = "enforce"
    skill_internal_auto: bool = True
    skill_image_consent: bool = True
    image_model_contracts_file: str = ""
    image_model_results_file: str = ""
    skill_apimaster_contracts_file: str = ""
    skill_image_providers: frozenset[str] | None = None
    execution_contract_stopped: bool = False
    openai_api_key: str = ""
    openai_prompt_cache_org_ids: frozenset[UUID] = frozenset()
    anthropic_api_key: str = ""
    google_api_key: str = ""
    chat_stream_retry_providers: frozenset[StreamRetryProvider] = frozenset()
    chat_stream_retry_origins: dict[StreamRetryProvider, frozenset[HttpOrigin]] = Field(
        default_factory=dict
    )

    naver_client_id: str = ""
    naver_client_secret: str = ""

    google_cse_id: str = ""

    basic_tools_v2: bool = True
    calculator_disabled: bool = False
    tool_installation_v2: bool = True
    research_company_keys: bool = True
    research_tavily_enabled: bool = True

    google_chat_webhook_url: str = ""

    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    google_oauth_refresh_token: str = ""

    encryption_key: str = ""

    encryption_keys: str = ""

    external_secrets_enabled: bool = False
    vault_url: str = ""
    vault_token: str = ""
    vault_kv_mount: str = "secret"

    credential_rotation_cron: str = "0 3 * * 0"
    scheduler_leadership_poll_seconds: float = 5.0

    health_check_cron: str = "0 4 * * *"
    health_check_concurrency: int = 4
    refresh_token_gc_cron: str = "0 5 * * *"  # noqa: S105 — cron schedule; field name merely contains "token"
    refresh_token_gc_retention_days: int = 1
    draft_conversation_gc_cron: str = "15 * * * *"
    draft_conversation_gc_retention_hours: int = 24
    retention_sweep_enabled: bool = False
    retention_sweep_cron: str = "20 3 * * *"
    tenant_deletion_grace_days: int = 30
    tenant_export_ttl_days: int = 7
    tenant_purge_enabled: bool = False
    tenant_purge_cron: str = "40 3 * * *"
    tenant_export_stale_minutes: int = 120
    tenant_export_gc_cron: str = "55 * * * *"
    skill_draft_gc_cron: str = "45 * * * *"
    skill_draft_gc_retention_hours: int = 24
    skill_draft_abandon_days: int = 14
    orphan_attachment_gc_cron: str = "30 * * * *"
    orphan_attachment_gc_retention_hours: int = 24
    agent_avatar_gc_cron: str = "50 4 * * *"
    catalog_update_cron: str = "0 */6 * * *"
    health_check_history_retention_days: int = 90

    mcp_connection_timeout: int = 10
    mcp_call_timeout: int = 60
    tool_call_names_stored: bool = True
    mcp_read_only_trusted_origins: frozenset[HttpOrigin] = frozenset()
    tool_call_timeout: int = 30
    mcp_health_check_interval_minutes: int | None = None

    data_root: str = "./data"
    audit_archive_dir: str = ""
    spend_journal_replica_dir: str = ""

    skill_storage_dir: str = "./data/skills"
    skill_max_package_bytes: int = 52428800
    skill_max_package_files: int = 1000
    skill_node_binary: str = "node"
    skill_node_modules_dir: str = "./skill-node/node_modules"
    skill_sandbox_enabled: bool = Field(
        default_factory=lambda data: data.get("app_env") == "production"
    )
    skill_inspector_image: str = Field(default_factory=_local_inspector_image)
    skill_osv_root: str = ""
    skill_intake_chat_enabled: bool = True
    skill_sandbox_domain: str = "127.0.0.1:18080"
    skill_sandbox_api_key: str = ""
    skill_sandbox_use_server_proxy: bool = False
    skill_sandbox_image: str = "python:3.12-slim"
    skill_sandbox_cpu: str = "1"
    skill_sandbox_memory: str = "512Mi"
    skill_sandbox_allowed_domains: str = ""
    goal_sandbox_evidence_path: Path | None = Field(
        default_factory=lambda: _BUNDLED_EVIDENCE if _BUNDLED_EVIDENCE.is_file() else None
    )
    goal_sandbox_enabled: bool = Field(
        default_factory=lambda data: (
            data["skill_sandbox_enabled"] and data["goal_sandbox_evidence_path"] is not None
        )
    )
    goal_sandbox_warm_pool_enabled: bool = True
    goal_sandbox_warm_pool_idle_seconds: int = Field(default=600, ge=5)
    goal_sandbox_idle_seconds: int = Field(default=600, ge=15)
    goal_sandbox_retention_seconds: int = Field(default=1_800, ge=60)
    guardrail_pii_model_url: str = ""
    guardrail_pii_model_api_key: str = ""
    guardrail_pii_model_timeout_seconds: float = 15.0
    guardrail_default_template: str = "kr-minimum"
    conversation_gate_new_company_mode: Literal["off", "observe", "enforce"] = "observe"
    conversation_gate_ag_ui_max_bytes: int | None = Field(default=None, ge=1)
    conversation_gate_web_enabled: bool = True
    conversation_gate_web_default_enabled: bool = False
    tool_connection_card_enabled: bool = True
    tool_connection_wait_enabled: bool = True
    tool_connection_runtime_enabled: bool = True
    tool_manifest_prompt_enabled: bool = True
    conversation_gate_room_text_enabled: bool = True
    jobs_worker_concurrency: int = 2
    chat_run_execution: Literal["api", "worker"] = "worker"
    chat_run_worker_concurrency: int = Field(default=4, ge=1)
    chat_run_job_lease_seconds: int = Field(default=90, ge=30)
    agent_api_wait_seconds: int = Field(default=300, ge=1)
    jobs_poll_seconds: float = 2.0

    skill_evaluation_enabled: bool = True
    skill_evaluation_litellm_origin: HttpOrigin | None = None
    skill_evaluation_litellm_call_max_usd: Decimal | None = Field(
        default=None, gt=0, max_digits=12, decimal_places=8
    )
    skill_agent_evaluation_litellm_call_max_usd: Decimal | None = Field(
        default=None, gt=0, max_digits=12, decimal_places=8
    )
    skill_evaluation_max_concurrent: int = 1
    skill_agent_evaluation_max_concurrent: int = Field(default=1, ge=1)
    skill_agent_evaluation_run_timeout_seconds: int = Field(default=3600, ge=1, le=3600)
    skill_evaluation_queue_max_size: int = 20
    skill_evaluation_run_timeout_seconds: int = 180
    skill_evaluation_run_timeout_max_seconds: int = 1800
    skill_evaluation_case_timeout_seconds: int = 60

    k_skill_upstream_url: str = "https://github.com/NomaDamas/k-skill.git"
    k_skill_upstream_ref: str = "main"
    k_skill_sync_dir: str = "./data/upstreams/k-skill"
    k_skill_builtin_storage_dir: str = "./data/marketplace/k-skill"

    conversation_output_dir: str = "./data/conversations"

    upload_dir: str = "./data/uploads"
    document_read_v2: bool = True
    document_parse_formats: str = "docx,pptx,xlsx,hwp,hwpx,xls,ppt,odt,hml"
    document_range_tools: bool = True
    artifact_revisions: bool = True
    document_editor_build: Literal["auto", "on", "off"] = "auto"
    document_editor_enabled: bool = False
    document_engine_socket_dir: str = ""
    document_engine_image: str = ""
    document_hangul_image: str = ""
    document_studio_image: str = ""
    document_diagram_image: str = ""
    document_print_image: str = ""
    document_slide_charts_enabled: bool = False
    document_sheet_charts_enabled: bool = False
    document_word_import_enabled: bool = False
    document_hangul_import_enabled: bool = False
    document_hangul_pdf_enabled: bool = False
    document_worker_socket: str = ""
    document_worker_image: str = ""
    document_ocr_enabled: bool = True
    upload_max_bytes: int = 20 * 1024 * 1024

    artifact_storage_backend: Literal["local", "s3"] = "local"
    artifact_storage_dir: str = "./data/artifacts"
    artifact_max_bytes: int = 100 * 1024 * 1024
    artifact_max_files_per_run: int = 100
    artifact_preview_max_text_bytes: int = 1 * 1024 * 1024
    artifact_s3_endpoint_url: str = ""
    artifact_s3_bucket: str = ""
    artifact_s3_access_key_id: str = ""
    artifact_s3_secret_access_key: str = ""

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
    storage_s3_path_style: bool = True
    storage_s3_server_side_encryption: str = ""
    storage_s3_create_bucket: bool = False

    opensearch_url: str = ""
    opensearch_username: str = ""
    opensearch_password: str = ""
    korean_analyze_timeout_ms: int = 50
    memory_embedding_timeout_seconds: float = 1.0
    memory_recall_statement_timeout_ms: int = 300
    memory_recall_quality_dir: Path | None = None

    mcp_runtime_url: str = ""
    mcp_runtime_token_secret: str = ""
    connection_profiles_enabled: bool = True
    mcp_gateway_enabled: bool = True
    tool_search_enabled: bool = True
    tool_gateway_executors: str = "mcp,http,builtin,workflow"

    llm_route_health_enabled: bool = True
    llm_gateway_transport: Literal["direct", "agentgateway"] = "direct"
    llm_gateway_callers: str = (
        "followup,private_chat,room_router,memory,workflow_node,workflow_edit,model_routing,"
        "memory_search,memory_index,image_description,moderation,model_test,list_models,"
        "credential_test,health_check,builder,skill_builder,assistant,skill_eval,chat,trigger,"
        "api,middleware,chat_refusal_retry,chat_lease,tool_description"
    )
    llm_gateway_reserve: Literal["observe", "enforce"] = "enforce"
    llm_agentgateway_url: str = ""
    llm_authz_token_secret: str = ""
    llm_authz_gateway_secret: str = ""
    llm_authz_host: str = "127.0.0.1"
    llm_authz_port: int = 8097

    approval_grants_enforced: bool = True
    approval_ttl_minutes: int = Field(default=24 * 60, ge=5)
    approval_expiring_notice_minutes: int = Field(default=60, ge=1)
    trigger_min_interval_minutes: int = Field(default=15, ge=1)
    trigger_max_per_user: int = Field(default=20, ge=1)

    install_profile: Literal["minimal", "external_api", "gpu", "kubernetes", "airgapped"] = (
        "minimal"
    )

    builder_model_provider: str = "anthropic"
    builder_model_name: str = "claude-sonnet-4-6"
    builder_fallback_provider: str = "openai"
    builder_fallback_name: str = "gpt-5.4"
    assistant_model_provider: str = "anthropic"
    assistant_model_name: str = "claude-sonnet-4-6"

    default_agent_model: str = ""

    openrouter_api_key: str = ""
    image_gen_base_url: str = "https://openrouter.ai/api/v1"
    image_gen_model: str = "google/gemini-3.1-flash-image-preview"
    agent_image_dir: str = "./data/agents"
    agent_avatar_upload_enabled: bool = True
    user_avatar_dir: str = "./data/users"

    weekly_limit_writes_enabled: bool = True
    rate_limit_enabled: bool = True
    share_public_rate_limit: str = "60/minute"

    share_snapshot_cache_ttl_s: float = 60.0
    share_snapshot_cache_max: int = 1024

    langfuse_enabled: bool | None = None
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_base_url: str = ""
    langfuse_project: str = "moldy"
    langfuse_capture_input_output: bool = False
    langfuse_redaction_enabled: bool = True
    langfuse_sample_rate: float = 1.0

    jwt_secret: str = ""
    api_key_hash_secret: str | None = None
    jwt_algorithm: str = "HS256"
    auth_sid_cutover_at: int | None = Field(default=None, ge=0)
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 30
    refresh_rotation_grace_seconds: int = 10
    csrf_token_expire_minutes: int = 60
    cookie_name_access: str = "moldy_at"
    cookie_name_refresh: str = "moldy_rt"
    cookie_name_csrf: str = "moldy_csrf"
    cookie_secure: bool = False
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    cookie_domain: str | None = None
    allow_first_user_as_admin: bool = True

    account_mail_bootstrap: bool = False
    account_mail_issuance_paused: bool = False
    account_mail_signup_enabled: bool = True
    account_mail_local_smtp_port: int = Field(default=0, ge=0, le=65535)
    account_mail_test_recipient: str = ""
    account_public_origin: str = ""
    resend_api_key: SecretStr = SecretStr("")
    resend_from: str = ""

    e2e_seed_user_enabled: bool = False
    e2e_capture_tour: bool = False
    e2e_fixture_locale: Literal["ko", "en"] = "ko"
    e2e_user_email: str = "playwright-e2e@moldy.dev"
    e2e_user_password: str = "correct horse battery staple 42"  # noqa: S105 — local E2E seed account; inert unless e2e_seed_user_enabled
    e2e_user_name: str = ""
    e2e_scripted_model_enabled: bool = False
    e2e_test_helpers_enabled: bool = False
    e2e_independent_jobs_enabled: bool = False
    e2e_llm_base_url: str = ""
    e2e_llm_api_key: str = ""
    e2e_llm_model: str = ""
    conversation_goals_enabled: bool = True
    conversation_goal_org_ids: frozenset[UUID] = frozenset()
    chat_run_recovery_enabled: bool = True
    chat_run_recovery_max_attempts: int = Field(default=2, ge=0)
    chat_run_recovery_stale_after_seconds: int = Field(default=75, ge=15)
    chat_run_recovery_sweep_interval_seconds: int = Field(default=15, ge=1)
    chat_work_notifications_enabled: bool = True
    independent_chat_jobs_enabled: bool = True
    chat_run_stale_after_seconds: int = 300
    chat_run_stale_sweep_interval_seconds: int = 60
    chat_steer_enabled: bool = True
    moldy_full_access_enabled: bool = True
    moldy_access_ui_enabled: bool = True
    projects_rooms_enabled: bool = True
    projects_rooms_office_enabled: bool = True
    rooms_evaluated_routing_profiles: dict[UUID, str] = Field(default_factory=dict)
    inbox_agent_sources_enabled: bool = True
    team_messaging_enabled: bool = True
    team_split_enabled: bool = True
    team_messaging_budget: Decimal | None = Field(
        default=Decimal("1.00"), ge=0, max_digits=20, decimal_places=8
    )
    chat_steer_attachments_enabled: bool = True
    inbox_auto_run_limit: int = Field(default=5, ge=1)
    inbox_auto_run_cost_limit: float = Field(default=0, ge=0)
    compaction_marker_enabled: bool = True
    chat_archive_writes_enabled: bool = True
    child_tasks_enabled: bool = True
    prepared_run_lease_enabled: bool = True
    prepared_mcp_discovery_server_timeout_seconds: float = 3.0
    prepared_mcp_discovery_total_timeout_seconds: float = 5.0
    mcp_oauth_client_metadata_base_url: str = ""
    mcp_oauth_client_deployment: str = "default"

    cors_allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    _compose_pin: str = PrivateAttr(default="")

    @field_validator(
        "skill_evaluation_litellm_origin",
        "skill_evaluation_litellm_call_max_usd",
        "skill_agent_evaluation_litellm_call_max_usd",
        mode="before",
    )
    @classmethod
    def _optional_evaluation_gateway(cls, value: object) -> object:
        return None if value == "" else value

    @model_validator(mode="after")
    def _require_gateway(self) -> "Settings":
        if self.llm_gateway_transport == "agentgateway":
            if not gateway_origin(self.llm_agentgateway_url, origin_only=True):
                raise ValueError("LLM_AGENTGATEWAY_URL에는 게이트웨이의 HTTP(S) 주소가 필요합니다.")
            if len(self.llm_authz_token_secret.strip().encode()) < 32:
                raise ValueError("LLM_AUTHZ_TOKEN_SECRET을 32바이트 이상으로 설정하세요.")
        return self

    @model_validator(mode="after")
    def _pin_personal_image(self) -> "Settings":
        self._skill_sandbox_key_configured = bool(self.skill_sandbox_api_key.strip())
        if self.skill_sandbox_image == "moldy-skill-sandbox:local" and self._local_profile():
            try:
                pin = _COMPOSE_IMAGE.read_text(encoding="ascii").strip()
            except (OSError, UnicodeError):
                return self
            if re.fullmatch(r"sha256:[0-9a-f]{64}", pin):
                self._compose_pin = self.skill_sandbox_image = pin
                if "goal_sandbox_enabled" not in self.model_fields_set:
                    self.goal_sandbox_enabled = True
        return self

    _skill_sandbox_key_configured: bool = PrivateAttr(default=False)

    @property
    def skill_sandbox_key_configured(self) -> bool:
        return self._skill_sandbox_key_configured

    def _local_profile(self) -> bool:
        return (
            self.app_env == "dev"
            and self.install_profile == "minimal"
            and self.storage_backend == self.artifact_storage_backend == "local"
            and self.skill_sandbox_enabled
            and self.skill_sandbox_use_server_proxy
            and self.skill_sandbox_domain == "opensandbox:8090"
            and self.skill_sandbox_key_configured
            and self.goal_sandbox_evidence_path is None
        )

    @property
    def personal_docker(self) -> bool:
        return (
            self.goal_sandbox_enabled
            and bool(self._compose_pin)
            and self.skill_sandbox_image == self._compose_pin
            and self._local_profile()
        )

    @property
    def planned_sandbox_enabled(self) -> bool:
        return (
            (self.skill_sandbox_enabled or "skill_sandbox_enabled" not in self.model_fields_set)
            and self.app_env == "dev"
            and not self.personal_docker
            and bool(re.fullmatch(r"sha256:[a-f0-9]{64}", self.skill_sandbox_image))
        )

    @model_validator(mode="after")
    def _document_defaults(self) -> "Settings":
        if self.document_editor_build == "off":
            self.document_editor_enabled = False
            return self
        local = self.app_env == "dev" and not self.document_engine_socket_dir

        def pinned(image: str) -> bool:
            return bool(re.fullmatch(r"sha256:[a-f0-9]{64}", image))

        office = pinned(self.document_engine_image)
        hangul = pinned(self.document_hangul_image)
        bundled = (
            self.document_editor_build == "on"
            and office
            and hangul
            and pinned(self.document_print_image)
        )
        if "document_editor_enabled" not in self.model_fields_set:
            self.document_editor_enabled = (
                bundled
                or (
                    local
                    and (
                        office
                        or hangul
                        or pinned(self.document_studio_image)
                        or pinned(self.document_diagram_image)
                    )
                )
                or (
                    self.app_env == "dev"
                    and _local_text_editor(Path(__file__).resolve().parents[2] / "frontend")
                )
            )
        if self.document_editor_enabled:
            for field, ready in (
                ("document_slide_charts_enabled", local and office),
                ("document_sheet_charts_enabled", local and office),
                ("document_hangul_pdf_enabled", local and hangul),
                ("document_word_import_enabled", False),
                ("document_hangul_import_enabled", False),
            ):
                if (bundled or ready) and field not in self.model_fields_set:
                    setattr(self, field, True)
        return self

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_allowed_origins.split(",") if o.strip()]


_LANE_PATH_DEFAULTS: Final[dict[str, str]] = {
    "data_root": "backend/data",
    "audit_archive_dir": "backend/data/audit-archive",
    "spend_journal_replica_dir": "backend/spend-replica",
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
        if field_name == "audit_archive_dir" and not configured.audit_archive_dir:
            continue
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
