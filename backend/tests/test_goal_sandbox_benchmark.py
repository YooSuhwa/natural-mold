import copy
import hashlib
from pathlib import Path

import pytest

from scripts import benchmark_goal_sandbox as benchmark


@pytest.mark.parametrize("retained_first", [False, True])
async def test_files_are_restored_and_the_same_document_is_returned(retained_first: bool) -> None:
    size = 262_144
    report = await benchmark.measure("filesystem", size, 0, retained_first=retained_first)
    assert report["retained_first"] is retained_first
    per_call = report["arms"]["per_call"]
    retained = report["arms"]["retained"]
    expected = hashlib.sha256(benchmark.document(size).replace(b"|draft|", b"|final|")).hexdigest()

    for arm in (per_call, retained):
        assert arm["intermediate_sha256"] == arm["result_sha256"] == expected
        assert arm["downloaded_bytes"] == size + 64
        assert 0 < arm["preparation_seconds"] <= arm["total_seconds"]
    assert per_call["uploaded_bytes"] - retained["uploaded_bytes"] == 2 * size
    assert report["cost"] is None and report["passes_time_and_cost"] is None
    assert len(per_call["sandbox_ids"]) == 2
    assert len(retained["sandbox_ids"]) == 1


@pytest.fixture
def billing_case() -> tuple[dict, dict]:
    def arm(ids: list[str], total: float) -> dict:
        return {
            "sandbox_ids": ids,
            "total_seconds": total,
            "intermediate_sha256": "a" * 64,
            "result_sha256": "a" * 64,
        }

    report = {
        "run_id": "paired",
        "provider": "opensandbox",
        "schema_version": 1,
        "profile": {"image": "sha256:" + "0" * 64},
        "arms": {"per_call": arm(["step1", "step2"], 4), "retained": arm(["shared"], 3)},
    }
    invoice = {
        "run_id": "paired",
        "currency": "USD",
        "maintenance_cost": "0.04",
        "idle_limit_seconds": 600,
        "retention_limit_seconds": 1800,
        "evidence_ref": "sample-invoice",
        "totals_by_sandbox": {"step1": "0.10", "step2": "0.20", "shared": "0.30"},
    }
    return report, invoice


@pytest.mark.parametrize(
    ("total", "cost", "decision"),
    [
        (3, "0.30", True),
        (4, "0.29", True),
        (4, "0.30", False),
        (5, "0.29", False),
        (3, "0.31", False),
    ],
)
def test_time_and_reconciled_cost_gate(
    billing_case: tuple[dict, dict], total: float, cost: str, decision: bool
) -> None:
    report, invoice = billing_case
    report["arms"]["retained"]["total_seconds"] = total
    invoice["totals_by_sandbox"]["shared"] = cost
    assessed = benchmark.assess(report, invoice)
    assert assessed["passes_time_and_cost"] is decision
    assert assessed["cost"]["totals"]["per_call"] == "0.30"


def test_incomplete_or_unrelated_evidence_does_not_yield_a_decision(
    billing_case: tuple[dict, dict],
) -> None:
    report, invoice = billing_case
    missing = copy.deepcopy(invoice)
    del missing["totals_by_sandbox"]["shared"]
    for invalid in (missing, {**invoice, "run_id": "another"}, {**invoice, "evidence_ref": ""}):
        with pytest.raises(ValueError, match="Billing"):
            benchmark.assess(report, invalid)
    for value in ("-1", "infinity", "NaN", "invalid"):
        invoice["totals_by_sandbox"]["shared"] = value
        with pytest.raises(ValueError, match="Billing totals|Invalid amount"):
            benchmark.assess(report, invoice)
    with pytest.raises(ValueError, match="Billing must match"):
        benchmark.assess({**report, "provider": "filesystem"}, invoice)


async def test_operator_supplied_package_requires_network_denied_provider(tmp_path: Path) -> None:
    (tmp_path / "stage.py").write_bytes(benchmark.SCRIPT)
    with pytest.raises(ValueError, match="OpenSandbox provider"):
        await benchmark.measure("filesystem", 512, 0, skill_dir=tmp_path)


def test_measured_package_digest_is_the_published_tree_digest(tmp_path: Path) -> None:
    from app.skills.package_hash import compute_package_tree_hash

    package = tmp_path / "skill"
    script = package / "scripts" / "edit.py"
    script.parent.mkdir(parents=True)
    script.write_bytes(benchmark.SCRIPT)
    (package / "SKILL.md").write_text("Reviewed test skill.")
    (package / ".DS_Store").write_text("ignored")
    files, digest = benchmark.packaged_workload(tmp_path / "frozen", package, "scripts/edit.py")
    assert files == {"SKILL.md": b"Reviewed test skill.", "scripts/edit.py": benchmark.SCRIPT}
    assert digest == compute_package_tree_hash(package)
    with pytest.raises(ValueError, match="entrypoint"):
        benchmark.packaged_workload(tmp_path / "another", package, "../script.py")


async def test_two_immutable_skills_share_only_the_private_document(tmp_path: Path) -> None:
    from app.skills.package_hash import digest_package_files

    stages: list[benchmark.Package] = []
    for role in ("edit", "verify"):
        script = f"import sys\nassert sys.argv[1] == {role!r}\n".encode() + benchmark.SCRIPT
        files = {"step.py": script}
        stages.append(
            benchmark.Package(files, digest_package_files(sorted(files.items())), "step.py")
        )
    packages = (stages[0], stages[1])
    source = benchmark.document(2048)
    arms = {}
    for retain in (True, False):
        arm = await benchmark.measure_arm(
            "filesystem",
            tmp_path / str(retain),
            source,
            packages,
            private_intermediate=True,
            retain=retain,
            idle_seconds=0,
        )
        arms[arm.mode] = arm
        assert [step.skill_tree_sha256 for step in arm.stages] == [p.digest for p in packages]
        assert all(0 < step.total_seconds <= arm.total_seconds for step in arm.stages)
    assert packages[0].digest != packages[1].digest
    assert arms["retained"].stages[0].downloaded_bytes == 0
    assert arms["retained"].downloaded_bytes == 64
    assert arms["per_call"].stages[0].downloaded_bytes == len(source)
    assert arms["per_call"].result_sha256 == arms["retained"].result_sha256


def test_assessment_rejects_a_stage_with_a_different_package_or_billed_resource(
    billing_case: tuple[dict, dict],
) -> None:
    report, invoice = billing_case
    pair = ["a" * 64, "b" * 64]
    report["workload"] = {
        "skill_tree_sha256": pair[0],
        "skill_tree_sha256s": pair,
        "private_intermediate": True,
    }
    for name, arm in report["arms"].items():
        ids = arm["sandbox_ids"] if name == "per_call" else arm["sandbox_ids"] * 2
        arm["stages"] = [
            {
                "label": label,
                "skill_tree_sha256": digest,
                "sandbox_id": rid,
                "downloaded_bytes": 0,
                "total_seconds": 1,
            }
            for (label, _), digest, rid in zip(benchmark.STAGES, pair, ids, strict=True)
        ]
    assayed = benchmark.assess(report, invoice)
    assert assayed["passes_time_and_cost"]
    assert assayed["cost"]["stage_totals"] == {"per_call": ["0.10", "0.20"], "retained": None}
    for key, value, message in (
        ("skill_tree_sha256", pair[1], "same ordered packages"),
        ("sandbox_id", "another", "resource ID"),
        ("downloaded_bytes", 2048, "Private intermediate"),
    ):
        changed = copy.deepcopy(report)
        changed["arms"]["retained"]["stages"][0][key] = value
        with pytest.raises(ValueError, match=message):
            benchmark.assess(changed, invoice)


def test_assessment_requires_maintenance_in_the_retained_total(billing_case):
    report, invoice = billing_case
    with pytest.raises(ValueError, match="maintenance"):
        benchmark.assess(report, {**invoice, "maintenance_cost": "0.31"})
    for key in ("maintenance_cost", "idle_limit_seconds", "retention_limit_seconds"):
        with pytest.raises(ValueError, match="maintenance|Invalid amount"):
            benchmark.assess(report, {k: v for k, v in invoice.items() if k != key})
