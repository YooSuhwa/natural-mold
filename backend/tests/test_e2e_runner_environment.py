"""Child-environment boundary tests for the canonical E2E runner."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import e2e_runner_environment as environment_module
from e2e_runner_contract import E2eContractError, Project, build_e2e_dsns
from e2e_runner_environment import assert_pinned_node, build_lane_environment


def _environment(tmp_path: Path, project: Project = "scripted-smoke") -> dict[str, str]:
    dsns = build_e2e_dsns(password="secret", port=54321, database="moldy_e2e_scripted_run123")
    return build_lane_environment("scripted", project, dsns, tmp_path)


def test_transport_override_is_ignored(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NEXT_PUBLIC_CHAT_RUNTIME", "langgraph_v3")

    assert "NEXT_PUBLIC_CHAT_RUNTIME" not in _environment(tmp_path)


def test_capture_tour_is_limited_to_scripted_capture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("E2E_CAPTURE_TOUR", "1")

    assert _environment(tmp_path, "scripted-capture")["E2E_CAPTURE_TOUR"] == "1"
    with pytest.raises(E2eContractError, match="invalid_capture_tour"):
        _environment(tmp_path, "scripted-smoke")


def test_capture_tour_rejects_noncanonical_true(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("E2E_CAPTURE_TOUR", "true")

    with pytest.raises(E2eContractError, match="invalid_capture_tour"):
        _environment(tmp_path, "scripted-capture")


def test_loopback_mcp_fixtures_are_limited_to_synthetic_runs(tmp_path: Path) -> None:
    assert _environment(tmp_path, "scripted-full")["MCP_GATEWAY_ENABLED"] == "false"
    dsns = build_e2e_dsns(password="secret", port=54321, database="moldy_e2e_live_run123")
    env = build_lane_environment("live", "live-manual", dsns, tmp_path)
    assert "MCP_GATEWAY_ENABLED" not in env


def test_only_ci_limits_the_time_of_a_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("CI", raising=False)
    assert "E2E_TIME_LIMIT_MINUTES" not in _environment(tmp_path)

    monkeypatch.setenv("CI", "true")
    assert _environment(tmp_path)["E2E_TIME_LIMIT_MINUTES"] == "30"


def test_org_authz_opt_in_is_limited_to_scripted_full(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("E2E_ORG_AUTHZ", "1")

    assert _environment(tmp_path, "scripted-full")["E2E_ORG_AUTHZ"] == "1"
    with pytest.raises(E2eContractError, match="invalid_org_authz"):
        _environment(tmp_path, "scripted-smoke")
    monkeypatch.setenv("E2E_ORG_AUTHZ", "true")
    with pytest.raises(E2eContractError, match="invalid_org_authz"):
        _environment(tmp_path, "scripted-full")


def test_lane_environment_uses_only_the_fixed_runner_interpreter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given hostile Python controls, when the child env is built, then the runner wins."""
    monkeypatch.setenv("MOLDY_GATE_PYTHON", "/untrusted/gate-python")
    monkeypatch.setenv("PYTHON", "/untrusted/python")

    environment = _environment(tmp_path)

    assert environment["MOLDY_GATE_PYTHON"] == sys.executable
    assert "PYTHON" not in environment


@pytest.mark.parametrize("host_timezone", [None, "Asia/Seoul", "America/New_York"])
def test_server_timezone_matches_the_utc_browser(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host_timezone: str | None
) -> None:
    if host_timezone is None:
        monkeypatch.delenv("TZ", raising=False)
    else:
        monkeypatch.setenv("TZ", host_timezone)

    assert _environment(tmp_path)["TZ"] == "UTC"


@pytest.mark.parametrize(
    "project",
    ["scripted-smoke", "scripted-full", "scripted-capture", "live-manual"],
)
def test_isolated_next_build_directory_uses_dot_next_component(
    tmp_path: Path, project: Project
) -> None:
    environment = _environment(tmp_path, project)

    build_directory = Path(environment["E2E_NEXT_BUILD_DIR"])

    assert build_directory == tmp_path / "frontend" / ".next" / project
    assert build_directory.parent.name == ".next"
    assert tmp_path / "frontend" / "next" / project != build_directory


@pytest.mark.parametrize(
    ("version", "accepted"), [("v26.15.1\n", True), ("v26.15.0\n", False), ("v22.22.3\n", False)]
)
def test_node_version_guard_is_exact_and_preprovision(
    monkeypatch: pytest.MonkeyPatch, version: str, accepted: bool
) -> None:
    completed = environment_module.subprocess.CompletedProcess(["node"], 0, version, "")
    monkeypatch.setattr(environment_module.subprocess, "run", lambda *_args, **_kwargs: completed)

    if accepted:
        assert_pinned_node()
    else:
        with pytest.raises(E2eContractError, match="node_version_mismatch"):
            assert_pinned_node()


def test_chat_goal_notifications_only_forward_scripted_full_opt_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("E2E_CHAT_GOAL_NOTIFICATIONS", "1")
    assert _environment(tmp_path, "scripted-full")["E2E_CHAT_GOAL_NOTIFICATIONS"] == "1"
    with pytest.raises(E2eContractError, match="invalid_chat_goal_notifications"):
        _environment(tmp_path, "scripted-smoke")
    monkeypatch.setenv("E2E_CHAT_GOAL_NOTIFICATIONS", "true")
    with pytest.raises(E2eContractError, match="invalid_chat_goal_notifications"):
        _environment(tmp_path, "scripted-full")


def test_localized_captures_do_not_silently_replace_the_full_tour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("E2E_FIXTURE_LOCALE", "en")
    assert _environment(tmp_path, "scripted-capture")["E2E_FIXTURE_LOCALE"] == "en"
    monkeypatch.setenv("E2E_CAPTURE_TOUR", "1")
    with pytest.raises(E2eContractError, match="invalid_capture_tour"):
        _environment(tmp_path, "scripted-capture")


def test_every_run_with_skills_gets_the_local_sandbox_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(environment_module, "REPO_ROOT", tmp_path)
    assert "SKILL_SANDBOX_IMAGE" not in _environment(tmp_path, "scripted-capture")

    pin = tmp_path / "docker/skill-sandbox/e2e-image.id"
    pin.parent.mkdir(parents=True)
    image = "sha256:" + "a" * 64
    pin.write_text(image)
    for project in ("scripted-full", "scripted-capture"):
        assert _environment(tmp_path, project)["SKILL_SANDBOX_IMAGE"] == image
    assert "SKILL_SANDBOX_IMAGE" not in _environment(tmp_path, "scripted-smoke")

    pin.write_text("moldy-skill-sandbox:local")
    with pytest.raises(E2eContractError, match="invalid_skill_sandbox_image"):
        _environment(tmp_path, "scripted-capture")


def test_engine_images_require_a_complete_pair_and_scripted_full(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pin = "sha256:" + "a" * 64
    monkeypatch.setenv("E2E_DOCUMENT_ENGINE_IMAGE", pin)
    for invalid in (None, "repo:latest", pin + " "):
        if invalid is not None:
            monkeypatch.setenv("E2E_DOCUMENT_HANGUL_IMAGE", invalid)
        with pytest.raises(E2eContractError, match="invalid_document_images"):
            _environment(tmp_path, "scripted-full")
    monkeypatch.setenv("E2E_DOCUMENT_HANGUL_IMAGE", pin)
    assert _environment(tmp_path, "scripted-full")["E2E_DOCUMENT_ENGINE_IMAGE"] == pin
    with pytest.raises(E2eContractError, match="invalid_document_images"):
        _environment(tmp_path, "scripted-smoke")
    charts = "E2E_DOCUMENT_SHEET_CHARTS"
    monkeypatch.setenv(charts, "enabled")
    assert _environment(tmp_path, "scripted-full")[charts] == "enabled"
    monkeypatch.setenv(charts, "yes")
    with pytest.raises(E2eContractError, match="invalid_sheet_charts"):
        _environment(tmp_path, "scripted-full")
    monkeypatch.delenv(charts)
    option = "E2E_DOCUMENT_HANGUL_IMPORT"
    monkeypatch.setenv(option, "disabled")
    assert _environment(tmp_path, "scripted-full")[option] == "disabled"
    monkeypatch.setenv(option, "false")
    with pytest.raises(E2eContractError, match="invalid_hangul_import"):
        _environment(tmp_path, "scripted-full")
    monkeypatch.delenv(option)
    monkeypatch.setenv("E2E_DOCUMENT_HANGUL_PDF", "enabled")
    assert _environment(tmp_path, "scripted-full")["E2E_DOCUMENT_HANGUL_PDF"] == "enabled"
    monkeypatch.setenv("E2E_DOCUMENT_HANGUL_PDF", "on")
    with pytest.raises(E2eContractError, match="invalid_hangul_pdf"):
        _environment(tmp_path, "scripted-full")


def test_optional_slides_only_in_full_scripted_lane(monkeypatch, tmp_path):
    monkeypatch.setenv("E2E_DOCUMENT_SLIDES", "enabled")
    assert _environment(tmp_path, "scripted-full")["E2E_DOCUMENT_SLIDES"] == "enabled"
    monkeypatch.setenv("E2E_DOCUMENT_SLIDES", "invalid")
    with pytest.raises(E2eContractError, match="invalid_document_slides"):
        _environment(tmp_path, "scripted-full")


def test_optional_word_only_in_full_scripted_lane(monkeypatch, tmp_path):
    monkeypatch.setenv("E2E_DOCUMENT_WORD", "enabled")
    assert _environment(tmp_path, "scripted-full")["E2E_DOCUMENT_WORD"] == "enabled"
    with pytest.raises(E2eContractError, match="invalid_document_word"):
        _environment(tmp_path, "scripted-smoke")
    monkeypatch.setenv("E2E_DOCUMENT_WORD", "invalid")
    with pytest.raises(E2eContractError, match="invalid_document_word"):
        _environment(tmp_path, "scripted-full")


def test_printer_requires_full_local_image_set(monkeypatch, tmp_path):
    key = "E2E_DOCUMENT_PRINT_IMAGE"
    pin = "sha256:" + "d" * 64
    monkeypatch.setenv(key, pin)
    with pytest.raises(E2eContractError, match="invalid_document_print_image"):
        _environment(tmp_path, "scripted-full")
    monkeypatch.setenv("E2E_DOCUMENT_ENGINE_IMAGE", pin)
    monkeypatch.setenv("E2E_DOCUMENT_HANGUL_IMAGE", pin)
    assert _environment(tmp_path, "scripted-full")[key] == pin
    monkeypatch.setenv(key, "latest")
    with pytest.raises(E2eContractError, match="invalid_document_print_image"):
        _environment(tmp_path, "scripted-full")


@pytest.mark.parametrize("project", ["scripted-full", "scripted-protected-webkit"])
def test_protected_lane_owns_https_environment(monkeypatch, tmp_path, project):
    monkeypatch.setenv("E2E_PROTECTED_HTTPS", "1")
    for name in (
        "NODE_EXTRA_CA_CERTS",
        "E2E_BROWSER_WS",
        "E2E_BASE_URL",
        "E2E_API_BASE_URL",
        "CORS_ALLOWED_ORIGINS",
        "NEXT_PUBLIC_API_BASE_URL",
        "E2E_FRONTEND_PORT",
        "DATABASE_URL",
    ):
        monkeypatch.setenv(name, "untrusted")
    env = _environment(tmp_path, project)
    assert "untrusted" not in env.values()
    assert env["E2E_FRONTEND_PORT"] == "3154"
    assert env["E2E_BACKEND_PORT"] == "8154"
    assert env["E2E_BASE_URL"] == env["E2E_API_BASE_URL"] == "https://127.0.0.1:8443"
    assert env["CORS_ALLOWED_ORIGINS"] == env["NEXT_PUBLIC_API_BASE_URL"] == env["E2E_BASE_URL"]
    assert env["COOKIE_SECURE"] == "true"
    assert env["DEPLOYMENT_MODE"] == "multi_tenant"
    assert (
        env["DOCUMENT_READ_V2"]
        == env["DOCUMENT_RANGE_TOOLS"]
        == env["ARTIFACT_REVISIONS"]
        == "true"
    )
    assert "NODE_EXTRA_CA_CERTS" not in env and "E2E_BROWSER_WS" not in env


def test_protected_https_requires_explicit_project(monkeypatch, tmp_path):
    with pytest.raises(E2eContractError, match="invalid_protected_https"):
        _environment(tmp_path, "scripted-protected-webkit")
    cases: list[tuple[Project, str]] = [
        ("scripted-full", "true"),
        ("scripted-smoke", "1"),
        ("scripted-capture", "1"),
    ]
    for project, value in cases:
        monkeypatch.setenv("E2E_PROTECTED_HTTPS", value)
        with pytest.raises(E2eContractError, match="invalid_protected_https"):
            _environment(tmp_path, project)
