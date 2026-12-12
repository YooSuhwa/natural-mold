"""Write a wait's requirements together with the credential rows that wake it (2-1, D6)."""

from collections.abc import Iterable, Mapping
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.tool_connection_wait import ToolConnectionWait, ToolConnectionWaitCredential


def credential_ids(requirements: Iterable[Mapping[str, Any]]) -> set[UUID]:
    """Every credential id the unfiltered requirements name."""
    found: set[UUID] = set()
    for item in requirements:
        connect = item.get("connect")
        value = connect.get("credential_id") if isinstance(connect, Mapping) else None
        if value is None:
            continue
        try:
            found.add(value if isinstance(value, UUID) else UUID(str(value)))
        except ValueError:
            continue
    return found


async def set_requirements(
    db: AsyncSession, wait: ToolConnectionWait, requirements: Iterable[Mapping[str, Any]]
) -> None:
    """Replace the requirements and their credential rows in the caller's transaction."""
    items = [dict(item) for item in requirements]
    if wait.id is None:
        wait.id = uuid4()
    wait.requirements = items
    wanted = credential_ids(items)
    held = set(
        await db.scalars(
            select(ToolConnectionWaitCredential.credential_id).where(
                ToolConnectionWaitCredential.wait_id == wait.id
            )
        )
    )
    if gone := held - wanted:
        await db.execute(
            delete(ToolConnectionWaitCredential).where(
                ToolConnectionWaitCredential.wait_id == wait.id,
                ToolConnectionWaitCredential.credential_id.in_(gone),
            )
        )
    db.add_all(
        ToolConnectionWaitCredential(
            wait_id=wait.id, credential_id=credential_id, tenant_id=wait.tenant_id
        )
        for credential_id in sorted(wanted - held)
    )
