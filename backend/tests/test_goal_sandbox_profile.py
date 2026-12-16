"""Deployment and organization opt-in gates for a measured workspace profile."""

import copy
import json
from pathlib import Path
from uuid import uuid4

import pytest

from app.config import settings
from app.schemas.org import OrganizationSettings, OrganizationSettingsPatch
from app.services.goal_sandbox_profile import (
    goal_sandbox_provider_fingerprint,
    measured_skill_hashes,
    skill_tree_digest,
    workspace_readiness,
)
from app.skills.package_hash import compute_package_tree_hash


@pytest.fixture
def report(tmp_path, monkeypatch):
    data_root = tmp_path / "user-data"
    data_root.mkdir()
    operator = tmp_path / "operator"
    operator.mkdir()
    monkeypatch.setattr(settings, "data_root", str(data_root))
    image = "worker@sha256:" + "a" * 64
    monkeypatch.setattr(settings, "skill_sandbox_image", image)
    monkeypatch.setattr(settings, "goal_sandbox_evidence_path", operator / "assessed.json")
    data_hash = "b" * 64
    base = {
        "total_seconds": 10,
        "sandbox_ids": ["a", "b"],
        "intermediate_sha256": data_hash,
        "result_sha256": data_hash,
    }
    report = {
        "retained_first": False,
        "idle_seconds": 1,
        "provider": "opensandbox",
        "schema_version": 1,
        "run_id": str(uuid4()),
        "profile": {
            "domain": settings.skill_sandbox_domain,
            "cpu": settings.skill_sandbox_cpu,
            "memory": settings.skill_sandbox_memory,
            "image": image,
            "network_domains": [],
            "use_server_proxy": settings.skill_sandbox_use_server_proxy,
        },
        "workload": {"input_sha256": data_hash, "input_bytes": 1234, "skill_tree_sha256": "c" * 64},
        "arms": {
            "per_call": base,
            "retained": {**base, "sandbox_ids": ["c"], "total_seconds": 8},
        },
        "cost": {
            "currency": "KRW",
            "totals_by_sandbox": {"a": "10", "b": "10", "c": "20"},
            "maintenance_cost": "5",
            "idle_limit_seconds": settings.goal_sandbox_idle_seconds,
            "retention_limit_seconds": settings.goal_sandbox_retention_seconds,
            "evidence_ref": "invoice:comparison",
            "totals": {"per_call": "20", "retained": "20"},
        },
        "passes_time_and_cost": True,
    }

    report["workload"]["skill_tree_sha256s"] = ["c" * 64] * 2
    for name, arm in report["arms"].items():
        ids = arm["sandbox_ids"] if name == "per_call" else arm["sandbox_ids"] * 2
        arm["stages"] = [
            {"label": label, "sandbox_id": rid, "total_seconds": 3, "skill_tree_sha256": "c" * 64}
            for label, rid in zip(("edit", "verify"), ids, strict=True)
        ]
    return report


def paired(report):
    other = copy.deepcopy(report)
    other.update(run_id=str(uuid4()), retained_first=True)
    for arm in other["arms"].values():
        arm["sandbox_ids"] = [rid + "2" for rid in arm["sandbox_ids"]]
        for stage in arm["stages"]:
            stage["sandbox_id"] += "2"
    if other["cost"]:
        other["cost"]["totals_by_sandbox"] = {
            rid + "2": cost for rid, cost in other["cost"]["totals_by_sandbox"].items()
        }
    return [report, other]


def accepted(report, digest="c" * 64):
    path = settings.goal_sandbox_evidence_path
    assert path is not None
    path.write_text(json.dumps(paired(report)))
    return measured_skill_hashes(digest)


def test_operator_report_grants_only_exact_bytes_and_deployment(report, monkeypatch):
    assert accepted(report)
    assert not accepted(report, digest="d" * 64)
    before = goal_sandbox_provider_fingerprint()
    monkeypatch.setattr(settings, "skill_sandbox_domain", "different-deployment.test")
    assert not accepted(report)
    assert goal_sandbox_provider_fingerprint() != before


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("provider",), "filesystem"),
        (("cost",), None),
        (("cost", "evidence_ref"), " "),
        (("cost", "totals", "retained"), "21"),
        (("cost", "totals", "retained"), "NaN"),
        (("arms", "retained", "total_seconds"), 10),
        (("arms", "retained", "sandbox_ids"), ["a"]),
        (("arms", "retained", "result_sha256"), "e" * 64),
        (("profile", "network_domains"), ["allowed.test"]),
        (("passes_time_and_cost",), None),
    ],
)
def test_unmeasured_or_failed_gate_cannot_enable_retention(report, path, value):
    target = report
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    assert not accepted(report)


def test_refuse_mutable_images_and_files_under_data_root(report, monkeypatch):
    monkeypatch.setattr(settings, "skill_sandbox_image", "worker:latest")
    report["profile"]["image"] = "worker:latest"
    assert not accepted(report)
    image = "sha256:" + "e" * 64
    monkeypatch.setattr(settings, "skill_sandbox_image", image)
    report["profile"]["image"] = image
    assert accepted(report)
    monkeypatch.setattr(
        settings, "goal_sandbox_evidence_path", Path(settings.data_root) / "assessed.json"
    )
    assert not accepted(report)


def test_a_report_measured_through_another_proxy_route_authorizes_nothing(report, monkeypatch):
    """G4: whether traffic leaves through the server proxy is part of the measured deployment."""
    assert accepted(report)
    before = goal_sandbox_provider_fingerprint()
    monkeypatch.setattr(
        settings, "skill_sandbox_use_server_proxy", not settings.skill_sandbox_use_server_proxy
    )
    assert not accepted(report)
    assert goal_sandbox_provider_fingerprint() != before


def test_the_settings_screen_reads_why_the_measurement_does_not_authorize_reuse(
    report, monkeypatch
):
    path = settings.goal_sandbox_evidence_path
    assert path is not None
    assert workspace_readiness() == ("no_evidence", 0)
    path.write_text(json.dumps(paired(report)))
    assert workspace_readiness() == ("ready", 1)
    path.write_text("{not json")
    assert workspace_readiness() == ("evidence_invalid", 0)
    path.write_text(json.dumps(paired({**report, "profile": {**report["profile"], "cpu": "64"}})))
    assert workspace_readiness() == ("profile_mismatch", 0)
    slower = json.loads(json.dumps(report))
    slower["arms"]["retained"]["total_seconds"] = 11
    path.write_text(json.dumps(paired(slower)))
    assert workspace_readiness() == ("not_better", 0)
    monkeypatch.setattr(settings, "skill_sandbox_image", "worker:latest")
    assert workspace_readiness() == ("image_not_pinned", 0)


def test_org_setting_explicit_enable_and_reset():
    assert OrganizationSettings().goal_sandbox_enabled is False
    assert OrganizationSettingsPatch().update_values() == {}
    assert OrganizationSettingsPatch(goal_sandbox_enabled=True).update_values() == {
        "goal_sandbox_enabled": True
    }
    assert OrganizationSettingsPatch(goal_sandbox_enabled=None).update_values() == {
        "goal_sandbox_enabled": False
    }


def test_tree_digest_matches_package_hash_and_covers_all_uploaded_files(tmp_path: Path):
    files = [("script.py", b"main"), ("SKILL.md", "스킬".encode())]
    for rel, data in files:
        (tmp_path / rel).write_bytes(data)
    assert skill_tree_digest(files) == compute_package_tree_hash(tmp_path)
    assert skill_tree_digest([*files, ("extra", b"new")]) != compute_package_tree_hash(tmp_path)


def test_both_measured_packages_can_open_only_the_reviewed_pair(report):
    first, second = "c" * 64, "d" * 64
    report["workload"].update(skill_tree_sha256s=[first, second], private_intermediate=True)
    for name, arm in report["arms"].items():
        resources = arm["sandbox_ids"]
        stage_ids = resources if name == "per_call" else resources * 2
        arm["stages"] = [
            {
                "label": label,
                "skill_tree_sha256": digest,
                "sandbox_id": resource,
                "total_seconds": 3,
                "downloaded_bytes": 0,
            }
            for label, digest, resource in zip(
                ("edit", "verify"), (first, second), stage_ids, strict=True
            )
        ]
    assert accepted(report, first) == accepted(report, second) == (first, second)
    assert accepted(report, "e" * 64) is None
    report["workload"]["skill_tree_sha256s"] = [second, first]
    assert accepted(report, second) is None
    report["workload"]["skill_tree_sha256s"] = [first, second]
    report["arms"]["retained"]["stages"][0]["downloaded_bytes"] = 512
    assert accepted(report, first) is None
    report["arms"]["retained"]["stages"][0]["downloaded_bytes"] = 0
    report["workload"]["skill_tree_sha256s"] = [first, first]
    for arm in report["arms"].values():
        arm["stages"][1]["skill_tree_sha256"] = first
    assert accepted(report, first) == (first,)


def test_both_directions_need_independent_resources_and_matching_terms(report, monkeypatch):
    path = settings.goal_sandbox_evidence_path
    assert path is not None
    assert accepted(report)
    for payload in (report, [report], [report, report]):
        path.write_text(json.dumps(payload))
        assert workspace_readiness() == ("evidence_invalid", 0)
    for field, bad in (
        ("retained_first", False),
        ("run_id", report["run_id"]),
        ("idle_seconds", 3),
        ("passes_time_and_cost", False),
    ):
        pair = paired(report)
        pair[1][field] = bad
        path.write_text(json.dumps(pair))
        assert measured_skill_hashes("c" * 64) is None
    for key, value in (
        ("maintenance_cost", "21"),
        ("currency", "USD"),
        ("totals_by_sandbox", {"a2": 1, "b2": 2, "c2": 20}),
    ):
        pair = paired(report)
        pair[1]["cost"][key] = value
        path.write_text(json.dumps(pair))
        assert workspace_readiness() == ("evidence_invalid", 0)
    pair = paired(report)
    pair[1]["arms"]["retained"]["total_seconds"] = 11
    path.write_text(json.dumps(pair))
    assert workspace_readiness() == ("not_better", 0)
    assert accepted(report)
    monkeypatch.setattr(settings, "goal_sandbox_idle_seconds", 120)
    assert workspace_readiness() == ("profile_mismatch", 0)


def test_automatic_switch_requires_sandbox_and_evidence_and_respects_stop(report, monkeypatch):
    from app import config

    assert accepted(report)
    path = settings.goal_sandbox_evidence_path
    assert path is not None
    monkeypatch.setattr(config, "_BUNDLED_EVIDENCE", path)
    monkeypatch.delenv("GOAL_SANDBOX_ENABLED", raising=False)
    monkeypatch.delenv("GOAL_SANDBOX_EVIDENCE_PATH", raising=False)
    monkeypatch.setenv("SKILL_SANDBOX_ENABLED", "false")
    assert not config._load_settings().goal_sandbox_enabled
    monkeypatch.setenv("SKILL_SANDBOX_ENABLED", "true")
    assert config._load_settings().goal_sandbox_enabled
    monkeypatch.setenv("GOAL_SANDBOX_ENABLED", "false")
    assert not config._load_settings().goal_sandbox_enabled
    monkeypatch.delenv("GOAL_SANDBOX_ENABLED")
    path.unlink()
    assert not config._load_settings().goal_sandbox_enabled


def test_personal_compose_pins_only_its_healthy_local_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import config

    pin = tmp_path / "image-id"
    monkeypatch.setattr(config, "_COMPOSE_IMAGE", pin)
    monkeypatch.setattr(config, "_BUNDLED_EVIDENCE", tmp_path / "missing")
    for key in ("GOAL_SANDBOX_ENABLED", "GOAL_SANDBOX_EVIDENCE_PATH"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SKILL_SANDBOX_ENABLED", "true")
    monkeypatch.setenv("SKILL_SANDBOX_USE_SERVER_PROXY", "true")
    monkeypatch.setenv("SKILL_SANDBOX_DOMAIN", "opensandbox:8090")
    monkeypatch.setenv("SKILL_SANDBOX_API_KEY", "local-test")
    monkeypatch.setenv("SKILL_SANDBOX_IMAGE", "moldy-skill-sandbox:local")

    assert not config._load_settings().goal_sandbox_enabled
    pin.write_text("sha256:truncated")
    assert not config._load_settings().goal_sandbox_enabled
    digest = "sha256:" + "1" * 64
    pin.write_text(digest)
    local = config._load_settings()
    assert local.goal_sandbox_enabled and local.personal_docker
    assert local.skill_sandbox_image == digest
    for key, value in {
        "GOAL_SANDBOX_ENABLED": "false",
        "SKILL_SANDBOX_ENABLED": "false",
        "SKILL_SANDBOX_USE_SERVER_PROXY": "false",
        "SKILL_SANDBOX_DOMAIN": "remote:8090",
        "SKILL_SANDBOX_API_KEY": "",
        "SKILL_SANDBOX_IMAGE": digest,
        "INSTALL_PROFILE": "kubernetes",
        "APP_ENV": "production",
        "STORAGE_BACKEND": "s3",
        "ARTIFACT_STORAGE_BACKEND": "s3",
    }.items():
        with monkeypatch.context() as patch:
            patch.setenv(key, value)
            configured = config._load_settings()
            assert not configured.personal_docker and not configured.goal_sandbox_enabled, key
    monkeypatch.setenv("GOAL_SANDBOX_EVIDENCE_PATH", str(tmp_path / "operator.json"))
    assert not config._load_settings().personal_docker


def test_per_call_document_inputs_pin_all_shipped_bytes() -> None:
    from app.agent_runtime.personal_sandbox_document import BUNDLED_DOCUMENT_HASHES

    root = Path(__file__).resolve().parents[1] / "app/seed/system_skill_packages"
    assert set(BUNDLED_DOCUMENT_HASHES) == {
        "docx-document",
        "pptx-presentation",
        "xlsx-spreadsheet",
    }
    for slug, digest in BUNDLED_DOCUMENT_HASHES.items():
        assert compute_package_tree_hash(root / slug) == digest


def test_personal_document_stages_only_one_private_json(tmp_path: Path) -> None:
    from app.agent_runtime.personal_sandbox_document import document_input, read_input
    from app.agent_runtime.skill_sandbox import SkillSandboxError

    args = ["node", "scripts/create_docx.cjs", "--output", "demo.docx", "--input"]
    assert document_input([*args, "examples/e2e-docx.json"]) == ""
    for unsafe in ("../input.json", "/workspace/outputs/.moldy-work/../file.json", "/etc/test"):
        assert document_input([*args, unsafe]) is None
    name = document_input([*args, "/workspace/outputs/.moldy-work/input.json"])
    assert name == "input.json"
    work = tmp_path / ".moldy-work"
    work.mkdir()
    (work / name).write_bytes(b"{}")
    assert read_input(tmp_path, name) == b"{}"
    (work / "link.json").symlink_to(work / name)
    with pytest.raises(SkillSandboxError):
        read_input(tmp_path, "link.json")
    work.rename(tmp_path / "outside")
    work.symlink_to(tmp_path / "outside", target_is_directory=True)
    with pytest.raises(SkillSandboxError):
        read_input(tmp_path, name)
