import asyncio

from opensandbox import SandboxManager
from opensandbox.exceptions import SandboxApiException
from opensandbox.models.sandboxes import SandboxFilter, SandboxInfo


class WorkspaceIdentityError(RuntimeError):
    pass


async def _get(manager: SandboxManager, provider_id: str) -> SandboxInfo | None:
    try:
        return await manager.get_sandbox_info(provider_id)
    except SandboxApiException as exc:
        if exc.status_code != 404:
            raise
        return None


async def owned_sandbox(
    manager: SandboxManager, metadata: dict[str, str], provider_id: str | None
) -> SandboxInfo | None:
    if provider_id:
        info = await _get(manager, provider_id)
        if info is None:
            return None
        if info.id != provider_id:
            raise WorkspaceIdentityError("Provider returned another sandbox.")
    else:
        page = await manager.list_sandbox_infos(SandboxFilter(metadata=metadata, page_size=2))
        if not page.sandbox_infos and page.pagination.total_items == 0:
            return None
        if len(page.sandbox_infos) != 1 or page.pagination.total_items != 1:
            raise WorkspaceIdentityError("Provider workspace discovery was ambiguous.")
        info = page.sandbox_infos[0]
    if any((info.metadata or {}).get(key) != value for key, value in metadata.items()):
        raise WorkspaceIdentityError("Provider returned a workspace owned by another scope.")
    return info


async def delete_owned_sandbox(
    manager: SandboxManager,
    metadata: dict[str, str],
    provider_id: str | None,
    *,
    require_match: bool,
    wait: bool,
) -> bool:
    info = await owned_sandbox(manager, metadata, provider_id)
    if info is None:
        return not require_match
    try:
        await manager.kill_sandbox(info.id)
    except SandboxApiException as exc:
        if exc.status_code != 404:
            raise
    if not wait:
        return await owned_sandbox(manager, metadata, info.id) is None
    for _ in range(10):
        if await owned_sandbox(manager, metadata, info.id) is None:
            return True
        await asyncio.sleep(0.5)
    return False
