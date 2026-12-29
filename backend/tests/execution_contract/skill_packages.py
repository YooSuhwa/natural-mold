"""Local acceptance lane. D, model and payment endpoint are supplied by the fixture."""

import asyncio
import os
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from app.marketplace import skill_execution_profiles as intake
from app.marketplace.skill_runtime import SkillRuntimeDescriptor
from app.models.marketplace import MarketplaceItem, MarketplaceVersion
from app.models.skill import AgentSkillLink, Skill
from app.models.skill_execution import SkillProfile
from app.services import verified_skill
from app.services.execution_contract.identity import digest
from app.skills.intake.evidence import profile_hash
from app.skills.package_hash import compute_package_tree_hash


def materialize(slug, path):
    src = Path(verified_skill.SCRIPT).parents[2] / slug
    if slug == "diagram-design":
        src = Path(os.environ["TEST_DIAGRAM_PACKAGE"])
        (path / "scripts").mkdir(parents=True)
        for name in ["export_png.py", "self_check.py", "verify-geometry.py"]:
            shutil.copyfile(src / "scripts" / name, path / "scripts" / name)
    else:
        shutil.copytree(src, path)
        if slug.endswith("-studio"):
            (path / "scripts").mkdir()
            shutil.copyfile(verified_skill.SCRIPT, path / "scripts/prepare.py")
    return compute_package_tree_hash(path)


async def attach(db, run, ctx, service, verdicts, slug, adapter, engine):
    path = ctx.runtime_root / slug
    sha = await asyncio.to_thread(materialize, slug, path)
    org = {"user_id": run.user_id, "tenant_id": run.tenant_id, "org_id": run.org_id}
    source = MarketplaceItem(**org, name=slug, slug=slug, resource_type="skill", status="published")
    db.add(source)
    await db.flush()
    version = MarketplaceVersion(
        item_id=source.id,
        version_label="1",
        version_number=1,
        resource_type="skill",
        payload_kind="skill_package",
        content_hash=sha,
    )
    db.add(version)
    await db.flush()
    skill = Skill(
        **org,
        kind="package",
        name=slug,
        slug=slug,
        current_revision_id=uuid4(),
        content_hash=sha,
        source_marketplace_item_id=source.id,
        source_marketplace_version_id=version.id,
    )
    db.add(skill)
    await db.flush()
    db.add(AgentSkillLink(agent_id=run.agent_id, skill_id=skill.id))
    if adapter:
        spec = {"adapter": adapter, "adapter_version": 1, "image_digest": engine}
        db.add(
            SkillProfile(
                source_item_id=source.id,
                source_version_id=version.id,
                distribution_sha256=sha,
                installed_sha256=sha,
                hash_version=1,
                spec=spec,
                state="active",
            )
        )
    assert skill.current_revision_id
    verdict = intake.Inspection(
        uuid4(),
        skill.current_revision_id,
        uuid4(),
        "1",
        sha,
        "a" * 64,
        profile_hash(skill),
        "c" * 64,
        "d" * 64,
        "allowed",
        datetime.now(UTC) + timedelta(hours=1),
        (service.binding,) if adapter == "image" else (),
    )
    verdicts[skill.id] = verdict
    ctx.descriptors[slug] = SkillRuntimeDescriptor(
        skill.id,
        slug,
        slug,
        "",
        path,
        path,
        revision_id=skill.current_revision_id,
        source_item_id=source.id,
        source_version_id=version.id,
        installed_sha256=sha,
        inspection_digest=digest(verdict.evidence()),
    )
