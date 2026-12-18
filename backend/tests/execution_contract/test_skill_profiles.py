import asyncio
import os
from dataclasses import replace

import pytest

from app.marketplace import skill_execution_profiles as profiles
from app.models.marketplace import MarketplaceItem, MarketplaceVersion
from app.models.skill import Skill
from app.services.execution_contract.identity import ContractError
from app.skills.execution import execution_plans as plans
from app.skills.execution.skill_adapters import isolated
from app.skills.intake.evidence import profile_hash
from app.skills.package_hash import compute_package_tree_hash
from tests.execution_contract.test_skill_plans import fixture

SOURCE = "구역,건수\n동부,12\n\n서부,18\n".encode()
RESULT = "구역,건수\n동부,12\n서부,18\n".encode()
SCRIPT = b"""from pathlib import Path
import sys,os
assert sorted(Path('/job').iterdir()) == [Path('/job/inputs'), Path('/job/package')]
assert list(Path('/job/inputs').iterdir()) == [Path(sys.argv[2])]
assert not list(Path('/tmp/out').iterdir())
assert not Path('/var/run/docker.sock').exists()
assert not os.getenv('OPENAI_API_KEY')
Path(sys.argv[4]).write_bytes(Path(sys.argv[2]).read_bytes().replace(b'\\n\\n',b'\\n'))
"""
COMMAND = "python scripts/clean.py --input source.csv --output result.csv"
SPEC = {
    "adapter": "isolated_script",
    "adapter_version": 1,
    "image_digest": os.getenv("TEST_STUDIO_IMAGE", "sha256:" + "f" * 64),
    "argv": ["python", "scripts/clean.py", "--input", "{input}", "--output", "{output}"],
    "inputs": [{"role": "source", "type": "text/csv", "max_count": 1, "max_bytes": 1048576}],
    "outputs": [
        {
            "role": "result",
            "type": "text/csv",
            "new_only": True,
            "max_count": 1,
            "max_bytes": 1048576,
        }
    ],
    "hosts": [],
    "credential_bindings": [],
    "effects": ["create_version"],
}


async def test_different_source_never_inherits_profile(db, tmp_path, monkeypatch):
    run, _, ctx, _, verdicts = await fixture(db, tmp_path, monkeypatch)
    skill = await db.get_one(Skill, ctx.descriptors["renamed"].id)
    path = ctx.runtime_root / "renamed"
    await asyncio.to_thread((path / "scripts" / "clean.py").write_bytes, SCRIPT)
    sha = await asyncio.to_thread(compute_package_tree_hash, path)
    skill.content_hash = sha
    source = MarketplaceItem(
        tenant_id=run.tenant_id,
        org_id=run.org_id,
        user_id=run.user_id,
        name="Original",
        slug="original",
        resource_type="skill",
        status="published",
    )
    db.add(source)
    await db.flush()
    version = MarketplaceVersion(
        item_id=source.id,
        version_label="1",
        version_number=1,
        resource_type="skill",
        payload_kind="skill_package",
        content_hash="a" * 64,
    )
    db.add(version)
    await db.flush()
    skill.source_marketplace_item_id = source.id
    skill.source_marketplace_version_id = version.id
    proof = replace(
        verdicts[0], source_version="1", execution_tree_hash=sha, profile_digest=profile_hash(skill)
    )
    row = await profiles.register_profile(db, version.id, path, version.content_hash, SPEC)
    assert row.installed_sha256 == sha
    assert await profiles.register_profile(db, version.id, path, version.content_hash, SPEC) is row
    with pytest.raises(ContractError):
        await profiles.register_profile(
            db, version.id, path, version.content_hash, {**SPEC, "hosts": ["example.org"]}
        )
    await db.commit()
    assert await profiles.registered(db, skill, proof) == row
    other = replace(proof, profile_digest="f" * 64)
    with pytest.raises(ContractError):
        await profiles.registered(db, skill, other)
    with pytest.raises(ContractError):
        await profiles.registered(db, skill, replace(proof, execution_tree_hash="0" * 64))
    version.content_hash = "e" * 64
    await db.flush()
    with pytest.raises(ContractError):
        await profiles.registered(db, skill, proof)
    version.content_hash = row.distribution_sha256
    row.state = "retired"
    await db.flush()
    with pytest.raises(ContractError):
        await profiles.registered(db, skill, proof)
    with pytest.raises(ContractError):
        await profiles.register_profile(db, version.id, path, version.content_hash, SPEC)
    skill.source_marketplace_version_id = None
    assert await profiles.registered(db, skill, proof) is None


@pytest.mark.parametrize(
    "command",
    [
        COMMAND + " --output other.csv",
        COMMAND.replace("source.csv", "../file.csv"),
        COMMAND.replace("result.csv", "Source.csv"),
        COMMAND + "; true",
        COMMAND.replace("python", "bash"),
    ],
)
def test_csv_rejects_extra_access(command):
    with pytest.raises(ContractError):
        isolated.validate(plans.parse(command), SPEC)


@pytest.mark.parametrize("data", [b"", SOURCE, RESULT.replace(b"18", b"19"), RESULT[::-1]])
def test_no_changed_values(data):
    with pytest.raises((ContractError, UnicodeError)):
        isolated.verify(SOURCE, data)


async def test_csv_registered_isolation(tmp_path):
    if not os.getenv("TEST_STUDIO_IMAGE"):
        pytest.skip("TEST_STUDIO_IMAGE required")
    cmd = plans.parse(COMMAND)
    assert isolated.validate(cmd, SPEC) == ["source.csv"]
    await asyncio.to_thread((tmp_path / "sibling.csv").write_bytes, b"private")
    job = tmp_path / "job"
    await asyncio.to_thread(job.mkdir)
    isolated.stage(job / "package", {cmd[1]: SCRIPT})
    isolated.stage(job / "inputs", {cmd[3]: SOURCE})
    output = await isolated.container(
        SPEC["image_digest"],
        job,
        [cmd[1], cmd[2], "/job/inputs/source.csv", cmd[4], "/tmp/out/result.csv"],
    )
    assert output == RESULT
    isolated.verify(SOURCE, output)
    assert await asyncio.to_thread((job / "inputs" / "source.csv").read_bytes) == SOURCE


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo"])
def test_manifest_only_allows_single_regular_file(tmp_path, kind):
    root = tmp_path / "mount"
    root.mkdir()
    outside = tmp_path / "private.txt"
    outside.write_text("private")
    member = root / "task.txt"
    if kind == "symlink":
        member.symlink_to(outside)
    elif kind == "hardlink":
        member.hardlink_to(outside)
    else:
        os.mkfifo(member)
    with pytest.raises(ContractError, match="unsafe_path"):
        profiles.manifest(root)


async def test_isolation_requires_installed_engine_before_launch(monkeypatch, tmp_path):
    from app.services import document_images

    pin = "sha256:" + "f" * 64
    monkeypatch.setattr(document_images, "local_image_available", lambda image: False)

    async def unexpected_launch(*args, **kwargs):
        pytest.fail("started without an installed engine")

    monkeypatch.setattr(isolated.asyncio, "create_subprocess_exec", unexpected_launch)
    with pytest.raises(ContractError, match="engine_unavailable"):
        await isolated.container(pin, tmp_path, [])
