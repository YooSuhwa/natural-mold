"""Control-plane operations on one provider sandbox tagged at creation by Moldy."""

from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from datetime import timedelta
from uuid import UUID

from opensandbox import Sandbox, SandboxManager
from opensandbox.models.sandboxes import SandboxInfo

from app.agent_runtime import skill_sandbox
from app.agent_runtime.goal_sandbox_provider import goal_workspace_metadata, valid_output_name
from app.agent_runtime.sandbox_lifecycle import (
    WorkspaceIdentityError as WorkspaceIdentityError,
)
from app.agent_runtime.sandbox_lifecycle import (
    delete_owned_sandbox,
    owned_sandbox,
)


async def _owned(
    manager: SandboxManager, workspace_id: UUID, provider_id: str | None
) -> SandboxInfo | None:
    return await owned_sandbox(manager, goal_workspace_metadata(workspace_id), provider_id)


@asynccontextmanager
async def _manager() -> AsyncIterator[SandboxManager]:
    manager = await SandboxManager.create(skill_sandbox.connection_config(15))
    try:
        yield manager
    finally:
        await manager.close()


async def pause(workspace_id: UUID, provider_id: str | None) -> bool:
    async with _manager() as manager:
        info = await _owned(manager, workspace_id, provider_id)
        if info is None:
            return False
        if info.status.state.lower() == "paused":
            return True
        if info.status.state.lower() != "running":
            return False
        await manager.pause_sandbox(info.id)
        current = await _owned(manager, workspace_id, info.id)
        return current is not None and current.status.state.lower() == "paused"


async def renew_standby(workspace_id: UUID, provider_id: str, lifetime: timedelta) -> bool:
    """Extend only an idle reservation that still has its original provider identity."""
    async with _manager() as manager:
        if await _owned(manager, workspace_id, provider_id) is None:
            return False
        await manager.renew_sandbox(provider_id, lifetime)
        return True


async def delete(
    workspace_id: UUID, provider_id: str | None, *, require_match: bool = False
) -> bool:
    async with _manager() as manager:
        return await delete_owned_sandbox(
            manager,
            goal_workspace_metadata(workspace_id),
            provider_id,
            require_match=require_match,
            wait=require_match,
        )


async def read_completed_outputs(
    workspace_id: UUID, provider_id: str | None, names: set[str]
) -> dict[str, bytes] | None:
    async with _manager() as manager:
        info = await _owned(manager, workspace_id, provider_id)
        if info is None:
            return None
        if info.status.state.lower() != "running":
            raise WorkspaceIdentityError("Recovered writer is not in a readable state.")
        sandbox = await Sandbox.connect(
            info.id, connection_config=skill_sandbox.connection_config(15)
        )
        try:
            files: dict[str, bytes] = {}
            total = 0
            for name in names:
                if not valid_output_name(name):
                    raise ValueError("Invalid filename in workspace receipt.")
                chunks = await sandbox.files.read_bytes_stream(f"/workspace/.moldy-export/{name}")
                data = bytearray()
                async with aclosing(chunks):
                    async for chunk in chunks:
                        total += len(chunk)
                        if (
                            len(data) + len(chunk) > skill_sandbox.MAX_OUTPUT_FILE_BYTES
                            or total > skill_sandbox.MAX_OUTPUT_TOTAL_BYTES
                        ):
                            raise ValueError("Workspace receipt exceeds the output limits.")
                        data.extend(chunk)
                files[name] = bytes(data)
            return files
        finally:
            await sandbox.close()
