from __future__ import annotations

import os

from dotenv import load_dotenv

if os.environ.get("MOLDY_DISABLE_ENV_FILE") != "true":
    load_dotenv()

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

if not logging.getLogger().handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.exception_handlers import UnhandledErrorResponse, register_exception_handlers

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
from app.services import account_mail, account_mail_outbox
from app.services.skill_evaluation_worker import skill_evaluation_worker
from app.services.spend_writer import spend_queue


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    async with lifespan_cleanup_boundary(shutdown_runtime_resources), _lifespan_started(app):
        try:
            yield
        finally:
            await app.state.room_timeline_hub.close()


async def _lock_seed_catalog(db: AsyncSession) -> None:
    if is_postgres(db):
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtext('moldy.seed.catalog'))"))


@asynccontextmanager
async def _lifespan_started(app: FastAPI) -> AsyncGenerator[None, None]:
    enforce_production_safety(settings)
    await enforce_rls_role_safety(settings)

    async with platform_session("seed.startup") as db:
        await _lock_seed_catalog(db)
        if not settings.moldy_full_access_enabled or not settings.moldy_access_ui_enabled:
            from app.authz.moldy_private import expire_access
            from app.services.moldy_access_state import now

            await expire_access(db, now(), all_logins=True)
        result = await db.execute(select(Model).limit(1))
        if not result.scalar_one_or_none():
            for model_data in DEFAULT_MODELS:
                clean = {
                    k: v
                    for k, v in model_data.items()
                    if k not in {"provider_id", "api_key_encrypted"}
                }
                db.add(Model(**clean))
        else:
            await backfill_default_model_context_windows(db)

        existing_tmpl = await db.execute(select(Template.name))
        existing_tmpl_names = {r[0] for r in existing_tmpl.all()}
        for tmpl_data in DEFAULT_TEMPLATES:
            if tmpl_data["name"] not in existing_tmpl_names:
                db.add(Template(**tmpl_data))

        await db.commit()

        try:
            await seed_e2e_user(db)
            await db.commit()
        except Exception:
            await db.rollback()
            logger.exception("seed_e2e_user failed — continuing startup.")

        try:
            await _lock_seed_catalog(db)
            await seed_e2e_scripted_model(db)
            await db.commit()
        except Exception:
            await db.rollback()
            logger.exception("seed_e2e_scripted_model failed — continuing startup.")

        try:
            await _lock_seed_catalog(db)
            await seed_e2e_llm(db)
            await db.commit()
        except Exception:
            await db.rollback()
            logger.exception("seed_e2e_llm failed — continuing startup.")

        try:
            await _lock_seed_catalog(db)
            await seed_default_marketplace_skills(db)
            await db.commit()
        except Exception:
            await db.rollback()
            logger.exception("seed_default_marketplace_skills failed — continuing startup.")

        if getattr(settings, "encryption_keys", ""):
            try:
                await _lock_seed_catalog(db)
                await bootstrap_system_credentials(db)
                await db.commit()
                await account_mail.bootstrap(db)
                await db.commit()
            except Exception:
                await db.rollback()
                logger.exception("bootstrap_system_credentials failed — continuing startup.")

        from app.agent_runtime.model_factory import (
            sync_env_fallback_from_credentials,
        )

        try:
            await sync_env_fallback_from_credentials(db)
        except Exception:
            logger.exception("sync_env_fallback_from_credentials failed — continuing startup.")

    from app.agent_runtime.checkpointer import init_checkpointer

    await init_checkpointer(
        settings.database_url_sync,
        min_size=settings.checkpointer_pool_min_size,
        max_size=settings.checkpointer_pool_max_size,
    )

    register_default_hooks()

    await open_authz_runtime(app)
    await sweep_stale_conversation_runs()
    from app.services.conversation_run_queue_worker import recover_conversation_queue

    await recover_conversation_queue()

    if settings.skill_evaluation_enabled:
        await skill_evaluation_worker.start(reconcile_stale=True)

    await spend_queue.start()
    wake.start()
    from app.services.room_progress_dispatcher import start_room_progress

    start_room_progress()

    await close_stale_at_startup()
    async with scheduler_leadership_runtime(), account_mail_outbox.delivery_runtime():
        yield


def create_app() -> FastAPI:
    logging.getLogger("uvicorn.access").addFilter(conversation_access_filter)
    logging.getLogger("slowapi").addFilter(room_rate_limit_filter)
    app = FastAPI(
        title="Moldy",
        description="AI Agent Builder API",
        version="0.1.2",
        lifespan=lifespan,
        docs_url=None if settings.app_env == "production" else "/docs",
        redoc_url=None if settings.app_env == "production" else "/redoc",
        openapi_url=None if settings.app_env == "production" else "/openapi.json",
    )

    from app.services.room_timeline_transport import install_room_timeline

    install_room_timeline(app)
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # type: ignore[arg-type]

    app.add_middleware(UnhandledErrorResponse)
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
            "X-Logout-Context",
            "Last-Event-ID",
            "If-Match",
            "Idempotency-Key",
            "X-Moldy-Timezone",
            "X-Client-Request-Id",
            "X-Room-Filename",
            "X-Room-File-Id",
            "X-Expected-Version",
            "X-Moldy-Private-Tab",
            "X-Moldy-Private-Inputs",
            "X-Moldy-Connection-Wait",
        ],
        expose_headers=[
            "X-Logout-Context",
            "ETag",
            "X-Run-Id",
            "X-Resume-Mode",
            "X-Request-Id",
            "X-Conversation-Id",
            "X-Stream-Protocol",
            "X-Moldy-Run-Id",
            "X-Moldy-Output-Policy-Version",
            "X-Moldy-Message-Id",
            "X-Moldy-Private-Inputs",
            "X-Moldy-Input-Id",
            "X-Moldy-Input-Status",
            "X-Moldy-Input-Position",
            "X-Moldy-Input-Revision",
        ],
    )

    from app.observability.request_context import RequestContextMiddleware
    from app.security.stream_session import StreamSessionMiddleware
    from app.skills.intake.body_limit import SkillBodyLimit

    app.add_middleware(SkillBodyLimit)
    app.add_middleware(StreamSessionMiddleware)
    app.add_middleware(RequestContextMiddleware)

    from app.router_registry import include_app_routers

    include_app_routers(app)
    register_exception_handlers(app)

    @app.get("/api/health")
    @authz_policy(PUBLIC)
    async def health_check():
        if settings.authz_mode == "legacy":
            return {"status": "ok"}
        authz = (await fga_health(settings)).status
        return {"status": "ok", "authz": authz}

    register_legacy_policies(app)
    return app


app = create_app()
