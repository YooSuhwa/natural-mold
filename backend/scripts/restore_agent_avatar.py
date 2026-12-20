from __future__ import annotations

import argparse
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import anyio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import SessionTenant, async_session, platform_session, tenant_session
from app.models.agent import Agent
from app.services.agent_image_paths import IMAGE_SOURCE_3D, IMAGE_SOURCE_GENERATED, is_render_name
from app.services.tenants.versioning import bump_timestamp


@dataclass(frozen=True, slots=True)
class RestoredAvatar:
    agent_id: uuid.UUID
    image_path: str | None
    previous_image_path: str | None
    image_source: str | None


def restored_source(path: str | None) -> str | None:
    if path is None:
        return None
    return IMAGE_SOURCE_3D if is_render_name(Path(path).name) else IMAGE_SOURCE_GENERATED


async def restore_agent_avatar(
    agent_id: uuid.UUID, *, maker: Callable[[], AsyncSession] = async_session
) -> RestoredAvatar:
    async with platform_session("agent_avatar_restore", maker=maker) as db:
        tenant_id = await db.scalar(select(Agent.tenant_id).where(Agent.id == agent_id))
    if tenant_id is None:
        raise LookupError(f"agent {agent_id} was not found")
    async with tenant_session(SessionTenant(tenant_id), maker=maker) as db:
        agent = await db.scalar(
            select(Agent)
            .where(Agent.id == agent_id, Agent.tenant_id == tenant_id)
            .with_for_update()
        )
        if agent is None:
            raise LookupError(f"agent {agent_id} was not found")
        current, previous = agent.image_path, agent.previous_image_path
        agent.image_path = previous
        agent.previous_image_path = current
        agent.image_source = restored_source(previous)
        agent.image_appearance_version = None
        agent.image_capture_version = None
        agent.updated_at = bump_timestamp(agent.updated_at).replace(tzinfo=None)
        await db.commit()
        return RestoredAvatar(agent_id, previous, current, agent.image_source)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Swap an agent's image with its previous image and mark it for recapture."
    )
    parser.add_argument("agent_id", type=uuid.UUID)
    args = parser.parse_args()
    result = anyio.run(restore_agent_avatar, args.agent_id)
    print(
        f"restored {result.agent_id}: image_path={result.image_path} "
        f"previous_image_path={result.previous_image_path} image_source={result.image_source}"
    )


if __name__ == "__main__":
    main()
