from __future__ import annotations

import os

from dotenv import load_dotenv

if os.environ.get("MOLDY_DISABLE_ENV_FILE") != "true":
    load_dotenv()  # .env → OS 환경 변수 (LangSmith 등 외부 SDK용)

import ssl
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

# 사내 프록시 SSL 인증서 — certifi CA + HC_SSL.pem 결합 번들 생성
_hc_cert = Path(os.path.expanduser("~/.ssl/HC_SSL.pem"))  # noqa: PTH111 — Path.expanduser crashes on unresolvable $HOME
if _hc_cert.exists():
    import tempfile

    import certifi

    _combined = tempfile.NamedTemporaryFile(suffix=".pem", delete=False)
    with Path(certifi.where()).open("rb") as f:
        _combined.write(f.read())
    with _hc_cert.open("rb") as f:
        _combined.write(b"\n")
        _combined.write(f.read())
    _combined.close()

    os.environ["SSL_CERT_FILE"] = _combined.name
    os.environ["REQUESTS_CA_BUNDLE"] = _combined.name
    ssl_ctx = ssl.create_default_context(cafile=_combined.name)
    # Intentional stdlib monkey-patch so every default HTTPS context picks
    # up the combined corporate bundle.
    ssl._create_default_https_context = lambda: ssl_ctx  # noqa: SLF001

import logging

# Root logger 설정 — uvicorn 자체 logger 외 ``app.*`` logger 의 INFO/WARNING/
# ERROR 가 stdout 으로 도달하도록 한다. 미설정 시 ``logger.info()`` 호출이
# silent 하게 사라져 진단이 불가능 (e.g. credential resolution 분기 로그,
# stream_agent_response 의 partial flush 실패 로그).
#
# 운영 환경의 structured logger / log shipper 설정을 덮어쓰지 않도록 root
# handler 가 *비어있을 때만* basicConfig 적용. uvicorn ``--log-config`` /
# JSON formatter / OpenTelemetry handler 가 사전 등록된 경우 우회한다.
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.exception_handlers import register_exception_handlers

logger = logging.getLogger(__name__)


from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app.authz.ops_health import fga_health
from app.authz.policies import PUBLIC, authz_policy, register_legacy_policies
from app.authz.reconcile_launch import close_stale_at_startup
from app.authz.runtime import open_authz_runtime
from app.config import settings
from app.database import is_postgres, platform_session
from app.hooks import register_default_hooks
from app.jobs import wake
from app.models.model import Model
from app.models.template import Template
from app.rate_limit import limiter
from app.runtime_lifecycle import lifespan_cleanup_boundary, shutdown_runtime_resources
from app.scheduler import sweep_stale_conversation_runs
from app.scheduler_runtime import scheduler_leadership_runtime
from app.security.conversation_access_log import (
    conversation_access_filter,
    room_rate_limit_filter,
)
from app.security.production_check import enforce_production_safety
from app.security.rls_role_check import enforce_rls_role_safety
from app.seed.bootstrap_from_env import bootstrap_system_credentials
from app.seed.default_marketplace_skills import seed_default_marketplace_skills
from app.seed.default_models import (
    DEFAULT_MODELS,
    backfill_default_model_context_windows,
)
from app.seed.default_templates import DEFAULT_TEMPLATES
from app.seed.e2e_llm import seed_e2e_llm
from app.seed.e2e_scripted_model import seed_e2e_scripted_model
from app.seed.e2e_user import seed_e2e_user
from app.services.skill_evaluation_worker import skill_evaluation_worker
from app.services.spend_writer import spend_queue


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # Keep teardown around startup entry as well as the serving lifetime: startup
    # owners (checkpointer, workers, scheduler) may be acquired before a later
    # startup step raises.
    async with lifespan_cleanup_boundary(shutdown_runtime_resources), _lifespan_started(app):
        try:
            yield
        finally:
            await app.state.room_timeline_hub.close()


async def _lock_seed_catalog(db: AsyncSession) -> None:
    # Read/insert seeds in two replicas must agree on what the first one committed.
    if is_postgres(db):
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtext('moldy.seed.catalog'))"))


@asynccontextmanager
async def _lifespan_started(app: FastAPI) -> AsyncGenerator[None, None]:
    # Refuse boot on insecure prod config; emit dev hints otherwise.
    # Covers JWT secret, cookie Secure flag, first-user-admin toggle,
    # CORS origins, encryption keys — all the things that are safe
    # locally but catastrophic if shipped with their defaults.
    enforce_production_safety(settings)
    # I-06: with DB_RLS_ENABLED the app role must not own tables or bypass RLS.
    await enforce_rls_role_safety(settings)

    # Startup: seed default data.
    async with platform_session("seed.startup") as db:
        await _lock_seed_catalog(db)
        # Seed default models (insert if table empty).
        result = await db.execute(select(Model).limit(1))
        if not result.scalar_one_or_none():
            for model_data in DEFAULT_MODELS:
                # Strip legacy fields the new ``Model`` schema rejects.
                clean = {
                    k: v
                    for k, v in model_data.items()
                    if k not in {"provider_id", "api_key_encrypted"}
                }
                db.add(Model(**clean))
        else:
            # Backfill ``context_window`` for the seeded default models on DBs
            # created before it was seeded (single source of truth for the chat
            # context gauge + auto-summarization threshold). Only fills NULLs;
            # operator-customised windows are never overwritten.
            await backfill_default_model_context_windows(db)

        # Seed default templates (upsert by name).
        existing_tmpl = await db.execute(select(Template.name))
        existing_tmpl_names = {r[0] for r in existing_tmpl.all()}
        for tmpl_data in DEFAULT_TEMPLATES:
            if tmpl_data["name"] not in existing_tmpl_names:
                db.add(Template(**tmpl_data))

        await db.commit()

        try:
            await seed_e2e_user(db)
            await db.commit()
        except Exception:  # noqa: BLE001 — local e2e seed is non-fatal
            await db.rollback()
            logger.exception("seed_e2e_user failed — continuing startup.")

        try:
            await _lock_seed_catalog(db)
            await seed_e2e_scripted_model(db)
            await db.commit()
        except Exception:  # noqa: BLE001 — local e2e model seed is non-fatal
            await db.rollback()
            logger.exception("seed_e2e_scripted_model failed — continuing startup.")

        try:
            await _lock_seed_catalog(db)
            await seed_e2e_llm(db)
            await db.commit()
        except Exception:  # noqa: BLE001 — local e2e LLM seed is non-fatal
            await db.rollback()
            logger.exception("seed_e2e_llm failed — continuing startup.")

        try:
            await _lock_seed_catalog(db)
            await seed_default_marketplace_skills(db)
            await db.commit()
        except Exception:  # noqa: BLE001 — default marketplace seed is non-fatal
            await db.rollback()
            logger.exception("seed_default_marketplace_skills failed — continuing startup.")

        # Operator-managed system credentials seeded from env (Cipher V2). Stored
        # as ``is_system=True, user_id=NULL`` so they survive every user's
        # lifecycle and surface only to super_user-gated endpoints.
        if getattr(settings, "encryption_keys", ""):
            try:
                await _lock_seed_catalog(db)
                await bootstrap_system_credentials(db)
                await db.commit()
            except Exception:  # noqa: BLE001 — lifespan boundary
                await db.rollback()
                logger.exception("bootstrap_system_credentials failed — continuing startup.")

        # ADR-013 — sync builder/assistant `_ENV_FALLBACK` from credentials
        # so user-registered LLM keys (POST /api/credentials) are visible to
        # the builder helper without a server restart. ``.env`` keys keep
        # priority; this only fills empty slots.
        from app.agent_runtime.model_factory import (
            sync_env_fallback_from_credentials,
        )

        try:
            await sync_env_fallback_from_credentials(db)
        except Exception:  # noqa: BLE001 — lifespan boundary
            logger.exception("sync_env_fallback_from_credentials failed — continuing startup.")

    # Checkpointer 초기화 — psycopg v3 호환 URL 사용.
    from app.agent_runtime.checkpointer import init_checkpointer

    await init_checkpointer(
        settings.database_url_sync,
        min_size=settings.checkpointer_pool_min_size,
        max_size=settings.checkpointer_pool_max_size,
    )

    # Hook framework — register built-in hooks before any runtime call.
    register_default_hooks()

    # Recovered work checks the same authorization service as live requests.
    await open_authz_runtime(app)
    await sweep_stale_conversation_runs()
    from app.services.conversation_run_queue_worker import recover_conversation_queue

    await recover_conversation_queue()

    if settings.skill_evaluation_enabled:
        await skill_evaluation_worker.start(reconcile_stale=True)

    # Spend writer — drain queue in the background so spend rows accumulate
    # without blocking agent runs. Must start before any hook is invoked.
    await spend_queue.start()
    # Readers of runs that execute in another process wake on its commits.
    wake.start()
    from app.services.room_progress_dispatcher import start_room_progress

    start_room_progress()

    # One backend owns shared jobs at a time. Every process keeps checking the
    # PostgreSQL advisory lock so leadership fails over and DB-authored trigger
    # changes are reconciled even when they came through a non-leader worktree.
    await close_stale_at_startup()  # H-04: free reconcile runs a dead process left live
    async with scheduler_leadership_runtime():
        yield


def create_app() -> FastAPI:
    logging.getLogger("uvicorn.access").addFilter(conversation_access_filter)
    logging.getLogger("slowapi").addFilter(room_rate_limit_filter)
    app = FastAPI(
        title="Moldy",
        description="AI Agent Builder API",
        version="0.2.0",
        lifespan=lifespan,
    )

    # slowapi attaches per-request state via app.state.limiter. The handler
    # converts ``RateLimitExceeded`` into a 429 JSONResponse with a
    # ``Retry-After`` header.
    from app.services.room_timeline_transport import install_room_timeline

    install_room_timeline(app)
    app.state.limiter = limiter
    # slowapi's handler signature is narrower than FastAPI's ExceptionHandler
    # protocol (RateLimitExceeded vs Exception). Cast satisfies pyright.
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # type: ignore[arg-type]

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
        allow_headers=[
            "Content-Type",
            "Authorization",
            "X-Api-Key",
            "X-CSRF-Token",
            "Last-Event-ID",
            # Company and organization writes send their version (``If-Match``); without it
            # the browser's preflight fails every such write from another origin.
            "If-Match",
            "X-Client-Request-Id",
            "X-Room-Filename",
            "X-Room-File-Id",
            "X-Expected-Version",
        ],
        # W3-out — cross-origin (3000 → 8001) 에서 frontend 가 SSE stream 의
        # ``X-Run-Id`` (resume 식별자) / ``X-Resume-Mode`` (관찰성) 를 읽으려면
        # CORS expose_headers 에 명시해야 한다. 누락 시 browser fetch.headers.get
        # 은 항상 null 을 반환해 auto-resume 가 silent no-op.
        expose_headers=[
            "ETag",
            "X-Run-Id",
            "X-Resume-Mode",
            "X-Request-Id",
            "X-Conversation-Id",
            "X-Stream-Protocol",
            "X-Moldy-Run-Id",
            "X-Moldy-Output-Policy-Version",
            "X-Moldy-Message-Id",
            "X-Moldy-Input-Id",
            "X-Moldy-Input-Status",
            "X-Moldy-Input-Position",
            "X-Moldy-Input-Revision",
        ],
    )

    from app.observability.request_context import RequestContextMiddleware

    app.add_middleware(RequestContextMiddleware)

    from app.router_registry import include_app_routers

    include_app_routers(app)
    register_exception_handlers(app)

    @app.get("/api/health")
    @authz_policy(PUBLIC)
    async def health_check():
        if settings.authz_mode == "legacy":  # legacy never consults OpenFGA
            return {"status": "ok"}
        authz = (await fga_health(settings)).status  # 14.3: ok|degraded|down (H-04)
        return {"status": "ok", "authz": authz}

    register_legacy_policies(app)
    return app


app = create_app()
