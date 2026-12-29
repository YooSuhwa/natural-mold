"""Publish only the output of the claimed invocation, together with its tool receipt."""

from pathlib import Path

from sqlalchemy import select

from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.services.artifacts import proposals, recorder
from app.services.artifacts.file_proposals import read_verified_version
from app.skills.execution.execution_plans import fingerprint, require, scope


def expected_file(job, name):
    target = job.target
    adapter = target.evidence["runner"][0]
    if adapter == "studio":
        from app.services.document_studio.chat_draft import prepare

        draft = prepare(Path(job.args["skill_directory"]).name, target.argv[3])
        return name == draft.job.title + "." + draft.job.kind
    if adapter == "verified_document":
        return fingerprint(name) == target.evidence["output_rule"]
    if adapter == "image":
        return name in {f"image-{job.payment[0].hex}.{ext}" for ext in ("png", "jpg", "webp")}
    return name == Path(target.argv[-2] if adapter == "diagram" else target.argv[5]).name


async def publish(db, fence, job, content):
    if job.name == "export_saved_pdf":
        from uuid import uuid5

        from app.models.document_editing import DocumentCopyRequest

        key = uuid5(job.plan_id, "pdf:" + job.args["version_id"])
        copy = await db.get_one(DocumentCopyRequest, (fence.conversation_id, key))
        artifact = (
            await db.scalars(
                select(ConversationArtifact).filter_by(
                    **scope(fence),
                    id=copy.artifact_id,
                    assistant_msg_id=str(fence.run_id),
                    source_tool_name=job.name,
                    current_version_id=copy.version_id,
                    status="ready",
                )
            )
        ).one()
        artifact.tool_call_id = job.call_id
        await verify_output(db, job, artifact, artifact.sha256)
        return
    require(job.name == "execute_in_skill")
    files = (await recorder.snapshot_output_dir(job.stage)).files
    if job.target.evidence["output_rule"] == "review" or len(job.target.argv) == 2:
        require(not files and "OUTPUT_FILES:" not in content)
        return
    if job.target.evidence["runner"][0] == "bundled_document":
        from app.skills.execution.skill_adapters.bundled_documents import outputs

        names = outputs(job.target.argv)
        require(set(names) == set(files) and list(names) == job.target.evidence["output_rule"])
    else:
        require(len(files) == 1)
        names = tuple(files)
        require(expected_file(job, names[0]))
    require(content.endswith("OUTPUT_FILES: " + ", ".join(names)))
    await proposals.destination(db, fence.tenant, fence.conversation_id, lock=True)
    for name in names:
        state = files[name]
        require(state.sha256 and not (job.ctx.output_dir / name).exists())
        matching = select(ConversationArtifact).filter_by(**scope(fence), logical_path=name)
        require(
            not await db.scalar(matching.where(ConversationArtifact.status != "deleted")),
            "version_conflict",
        )
        context = recorder.ArtifactRuntimeContext(
            conversation_id=fence.conversation_id,
            org_context=fence.tenant,
            agent_id=job.ctx.agent_id,
            assistant_msg_id=str(fence.run_id),
            output_dir=job.stage,
        )
        events = await recorder.ingest_changed_files(
            db,
            context=context,
            deltas=[recorder.ArtifactDelta("created", state)],
            storage=recorder.get_artifact_storage_backend(),
            tool_call_id=job.call_id,
            fence=fence,
        )
        require(len(events) == 1)
        artifact = (
            await db.scalars(
                matching.filter_by(
                    assistant_msg_id=str(fence.run_id), tool_call_id=job.call_id, status="ready"
                )
            )
        ).one()
        await verify_output(db, job, artifact, state.sha256)


async def verify_output(db, job, artifact, sha256):
    version = await db.get_one(ArtifactVersion, artifact.current_version_id)
    require(artifact.sha256 == sha256 and version.version_number == 1)
    await read_verified_version(artifact, version, sha256)
    artifact.metadata_json = {
        **(artifact.metadata_json or {}),
        "skill_plan_id": str(job.plan_id),
        "skill_plan_digest": job.plan_digest,
        "skill_version_id": str(version.id),
        "skill_sha256": sha256,
    }
