"""Recover a managed document publish independently of output directory deltas."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import UUID

from app.models.document_generation_output import DocumentGenerationOutput
from app.schemas.document_editing import MAX_EDIT_BYTES
from app.services.artifacts.snapshots import ArtifactFileState, ArtifactSnapshot
from app.services.document_studio.sources import AuthorReceipt, Receipt


def _marker(path: Path, run_id: str) -> Path:
    key = hashlib.sha256(f"{run_id}\0{path.name}".encode()).hexdigest()
    return path.parent / ".moldy-work" / f"publish-{key}"


def _managed(state: ArtifactFileState, run_id: str) -> bool:
    if (
        state.normalized.extension not in ("md", "docx", "pptx", "xlsx", "hwpx")
        or state.normalized.logical_path != state.path.name
    ):
        return False
    marker = _marker(state.path, run_id)
    return not marker.parent.is_symlink() and not marker.is_symlink() and marker.is_file()


def recover_pending(snapshot: ArtifactSnapshot, run_id: str) -> ArtifactSnapshot:
    return ArtifactSnapshot(
        files={name: state for name, state in snapshot.files.items() if not _managed(state, run_id)}
    )


def validate_document_output(
    state: ArtifactFileState, run_id: str, digest: str
) -> bool | Receipt | AuthorReceipt:
    if not _managed(state, run_id):
        return False
    marker = _marker(state.path, run_id)
    if state.normalized.extension != "md":
        from app.services.verified_skill import check

        if not 0 < state.size_bytes <= MAX_EDIT_BYTES or marker.stat().st_size > 131072:
            raise ValueError("Invalid generated document")
        meta = json.loads(marker.read_bytes())
        if (
            not isinstance(meta, dict)
            or meta.get("sha256") != digest
            or not isinstance(meta.get("draft"), str)
        ):
            raise ValueError("Invalid publication receipt")
        with state.path.open("rb") as f:
            data = f.read(MAX_EDIT_BYTES + 1)
        if len(data) != state.size_bytes or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Invalid publication bytes")
        return check(data, state.path.name, meta["draft"]) or True
    if marker.stat().st_size != 64 or marker.read_bytes() != digest.encode("ascii"):
        raise ValueError("Generated document does not match its publication digest")
    if not 0 < state.size_bytes <= MAX_EDIT_BYTES:
        raise ValueError("Invalid document size")
    with state.path.open("rb") as stream:
        data = stream.read(MAX_EDIT_BYTES + 1)
    if (
        len(data) != state.size_bytes
        or hashlib.sha256(data).hexdigest() != digest
        or not data.decode("utf-8-sig").strip()
        or b"\0" in data
    ):
        raise ValueError("Invalid Markdown output")
    return True


def generation_receipt(
    artifact_id: UUID,
    version_id: UUID,
    conversation_id: UUID,
    run_id: str,
    name: str,
    digest: str,
    *,
    studio: Receipt | AuthorReceipt | None = None,
) -> DocumentGenerationOutput:
    key = hashlib.sha256(f"{conversation_id}\0{name}".encode()).hexdigest()
    ext = Path(name).suffix.lower().lstrip(".")
    build = "markdown-document/1.0.0" if ext == "md" else "verified-document/1.0.0"
    validation: dict = (
        {"utf8": True, "nonempty": True, "sha256": True}
        if ext == "md"
        else {"spec_checked": True, "sha256": True, "format": ext}
    )
    if studio:
        build = f"{ext}-studio/1.0.0"
        if isinstance(studio, AuthorReceipt):
            build = f"{ext}-studio/2.0.0"
            validation.pop("spec_checked", None)
            validation.update(
                structure_checked=True, program_sha256=studio.program, engine_image=studio.image
            )
        validation["source_versions"] = [r.model_dump(mode="json") for r in studio.sources.values()]
    return DocumentGenerationOutput(
        artifact_id=artifact_id,
        version_id=version_id,
        run_id=run_id,
        output_id=key,
        request_hash=hashlib.sha256(f"{ext}-v1\0{key}\0{digest}".encode()).hexdigest(),
        checked_sha256=digest,
        generator_build=build,
        spec_revision=1,
        validation=validation,
    )
