"""Keep successful scheduled and API output when their lease directory is reclaimed."""

from dataclasses import replace
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.agent_execution_lifecycle import RuntimeOwnershipRequest
from app.services.artifact_storage import get_artifact_storage_backend
from app.services.artifacts.recorder import ArtifactRuntimeContext, ingest_changed_files
from app.services.artifacts.snapshots import ArtifactSnapshot, diff_snapshots, snapshot_output_dir


def with_prepared_output(request: RuntimeOwnershipRequest, root: Path) -> RuntimeOwnershipRequest:
    """Use the owner's completion transaction so a canceled or replaced run cannot publish."""
    directory = root / str(request.run_id) / "output"

    async def complete(db: AsyncSession) -> None:
        if directory.is_symlink() or directory.parent.is_symlink():
            raise ValueError("Invalid prepared output directory")
        snapshot = await snapshot_output_dir(directory)
        if snapshot.files:
            await ingest_changed_files(
                db,
                context=ArtifactRuntimeContext(
                    conversation_id=request.conversation_id,
                    org_context=request.context,
                    agent_id=request.root_agent_id,
                    assistant_msg_id=str(request.run_id),
                    output_dir=directory,
                    source_tool_name="prepared_invoke",
                ),
                deltas=diff_snapshots(ArtifactSnapshot(files={}), snapshot),
                storage=get_artifact_storage_backend(),
                tool_call_id=None,
            )
        if request.write_completion is not None:
            await request.write_completion(db)

    return replace(request, write_completion=complete)
