"""Operator controls for the personal Docker sandbox installation."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import sandbox_controls as controls
from app.authz.policies import SUPER, authz_policy
from app.cancel_deferred import finish_then_cancel
from app.dependencies import CurrentUser, get_db, require_platform_operator, verify_csrf
from app.models.goal_sandbox import GoalSandbox
from app.services import audit_service

router = APIRouter(prefix="/api/system", tags=["system"])


class SandboxEnvironment(BaseModel):
    key: str
    state: Literal["running", "paused", "ready", "standby", "other"]
    last_used: datetime | None
    cpu: float | None
    memory: int | None


class SandboxView(BaseModel):
    revision: int
    policy: controls.SandboxPolicy
    defaults: controls.SandboxPolicy
    history: list[controls.SandboxChange]
    sampled_at: datetime | None = None
    environments: list[SandboxEnvironment] | None = None


async def _view(db: AsyncSession, doc: controls.Document) -> SandboxView:
    view = SandboxView(
        revision=doc.revision,
        policy=controls.effective(doc),
        defaults=controls.defaults(),
        history=doc.history,
    )
    # Stop collecting when the last operator leaves the page.
    (controls.CONTROL / "probe").touch()
    try:
        metrics = json.loads((controls.IDENTITY / "metrics.json").read_bytes())
        if not 0 <= time.time() - metrics["at"] < 15:
            return view
        samples = metrics["rows"]
        owners = {
            row.provider_id: row
            for row in await db.execute(
                select(GoalSandbox.provider_id, GoalSandbox.state, GoalSandbox.last_used_at).where(
                    GoalSandbox.provider_id.in_([item["id"] for item in samples])
                )
            )
        }
        environments = []
        for item in samples:
            owner = owners.get(item["id"])
            state = "other"
            if item["paused"]:
                state = "paused"
            elif item["ephemeral"] or (owner and owner.state == "executing"):
                state = "running"
            elif owner and owner.state == "ready":
                state = "ready"
            elif not owner and item["standby"]:
                state = "standby"
            environments.append(
                SandboxEnvironment(
                    key=hashlib.sha256(item["id"].encode()).hexdigest()[:12],
                    state=state,
                    last_used=owner.last_used_at.replace(tzinfo=UTC) if owner else None,
                    cpu=item["cpu"],
                    memory=item["memory"],
                )
            )
        view.sampled_at = datetime.fromtimestamp(metrics["at"], UTC)
        view.environments = environments
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return view


@router.get("/sandboxes")
@authz_policy(SUPER)
async def get_sandboxes(
    db: AsyncSession = Depends(get_db),
    _user: CurrentUser = Depends(require_platform_operator),
) -> SandboxView | None:
    if not controls.available():
        return None
    try:
        return await _view(db, controls.read())
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "sandbox_controls_unavailable") from exc


@router.put("/sandboxes")
@authz_policy(SUPER)
async def update_sandboxes(
    payload: controls.SandboxUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_platform_operator),
    _csrf: None = Depends(verify_csrf),
) -> SandboxView:
    if not controls.available():
        raise HTTPException(409, "sandbox_controls_unavailable")
    try:
        return await finish_then_cancel(_save(payload, request, db, user))
    except controls.Conflict as exc:
        raise HTTPException(409, "sandbox_settings_changed") from exc
    except ValueError as exc:
        raise HTTPException(422, "invalid_sandbox_settings") from exc
    except (OSError, SQLAlchemyError) as exc:
        raise HTTPException(503, "sandbox_controls_unavailable") from exc


async def _save(
    payload: controls.SandboxUpdate, request: Request, db: AsyncSession, user: CurrentUser
) -> SandboxView:
    async with controls.stage(payload) as doc:
        # No fallible telemetry queries after the commit or publication.
        response = await _view(db, doc)
        await audit_service.record_event(
            db,
            actor_type="user",
            actor_user_id=user.id,
            actor_email_snapshot=user.email,
            owner_user_id=user.id,
            owner_email_snapshot=user.email,
            action=f"sandbox_settings.{payload.action}",
            target_type="sandbox_settings",
            target_id="personal",
            outcome="success",
            request=request,
            metadata={"revision": doc.revision, "policy": controls.effective(doc).model_dump()},
        )
        await db.commit()
    return response
