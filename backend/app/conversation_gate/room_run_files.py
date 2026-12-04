"""Apply Room file policy and live execution authority at the worker I/O boundary."""

import asyncio
from collections.abc import Callable

from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import recheck_room_execution
from app.conversation_gate.policy import read_room_publication_policy
from app.conversation_gate.room_files import RoomFileScope, inspect_room_file, room_file_media_type
from app.database import tenant_session


async def read_room_run_file(
    ctx: RoomExecutionContext,
    filename: str,
    *,
    legacy_content: Callable[[str], bytes | None] | None,
) -> bytes | None:
    from app.services.room_file_candidates import read_generated_file

    async with tenant_session(ctx) as db:
        content = await read_generated_file(db, ctx, safe_filename=filename)
    if content is not None:
        # Candidate history can remain visible after this physical attempt stops.
        async with tenant_session(ctx) as db:
            await recheck_room_execution(db, ctx, before_tool=True)
        return content
    if legacy_content is None:
        return None
    async with tenant_session(ctx) as db:
        policy = await read_room_publication_policy(db, ctx.tenant_id)
    raw = await asyncio.to_thread(legacy_content, filename)
    if raw is None:
        return None
    inspected = await inspect_room_file(
        policy,
        scope=RoomFileScope(
            ctx.tenant_id, ctx.room_id, ctx.user_id, "reference", ctx.assignment_id
        ),
        filename=filename,
        media_type=room_file_media_type(filename),
        content=raw,
        direction="ingress",
    )
    async with tenant_session(ctx) as db:
        await recheck_room_execution(db, ctx, before_tool=True)
        current = await read_room_publication_policy(db, ctx.tenant_id)
        if inspected.policy_version != current.version or inspected.filename != filename:
            raise PermissionError("permission_denied")
    return inspected.content


async def write_room_run_file(
    ctx: RoomExecutionContext, filename: str, text: str, *, previous: str | None = None
) -> str:
    from app.services.room_file_candidates import record_generated_file

    async with tenant_session(ctx) as db:
        policy = await read_room_publication_policy(db, ctx.tenant_id)
    checked = await inspect_room_file(
        policy,
        scope=RoomFileScope(ctx.tenant_id, ctx.room_id, ctx.user_id, "generate", ctx.assignment_id),
        filename=filename,
        media_type=room_file_media_type(filename),
        content=text.encode(),
        direction="egress",
    )
    # The SDK echoes the requested path on success, including the original filename.
    if checked.filename != filename:
        raise PermissionError("permission_denied")
    async with tenant_session(ctx) as db:
        await record_generated_file(db, ctx, checked=checked, expected_sha256=previous)
        await db.commit()
    return checked.filename
