"""Run-scoped child environment for the canonical E2E lifecycle."""

from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

from e2e_runner_contract import E2eContractError, E2eDsns, Lane, Project, lane_ports

REPO_ROOT = Path(__file__).resolve().parents[1]
CI_TIME_LIMIT_MINUTES = 30


def assert_pinned_node() -> None:
    env = {key: value for key, value in os.environ.items() if key in {"PATH", "HOME"}}
    node = shutil.which("node", path=env.get("PATH"))
    if node is None:
        raise E2eContractError("node_version_unavailable")
    try:
        result = subprocess.run(
            [node, "--version"],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise E2eContractError("node_version_unavailable") from error
    required_version = (REPO_ROOT / ".node-version").read_text().strip()
    if result.returncode != 0 or result.stdout.strip() != f"v{required_version}":
        raise E2eContractError("node_version_mismatch")


def _optional_frontend_controls(project: Project) -> dict[str, str]:
    controls: dict[str, str] = {}
    fixture_locale = os.environ.get("E2E_FIXTURE_LOCALE")
    if fixture_locale is not None:
        if project != "scripted-capture" or fixture_locale not in {"ko", "en"}:
            raise E2eContractError("invalid_fixture_locale")
        controls["E2E_FIXTURE_LOCALE"] = fixture_locale
    capture_tour = os.environ.get("E2E_CAPTURE_TOUR")
    if capture_tour is not None:
        if project != "scripted-capture" or capture_tour != "1" or fixture_locale is not None:
            raise E2eContractError("invalid_capture_tour")
        controls["E2E_CAPTURE_TOUR"] = capture_tour
    org_authz = os.environ.get("E2E_ORG_AUTHZ")
    if org_authz is not None:
        if project != "scripted-full" or org_authz != "1":
            raise E2eContractError("invalid_org_authz")
        controls["E2E_ORG_AUTHZ"] = org_authz
    goal_notifications = os.environ.get("E2E_CHAT_GOAL_NOTIFICATIONS")
    if goal_notifications is not None:
        if project != "scripted-full" or goal_notifications != "1":
            raise E2eContractError("invalid_chat_goal_notifications")
        controls["E2E_CHAT_GOAL_NOTIFICATIONS"] = goal_notifications
    images = {
        key: os.environ.get(key, "")
        for key in ("E2E_DOCUMENT_ENGINE_IMAGE", "E2E_DOCUMENT_HANGUL_IMAGE")
    }
    if any(images.values()):
        if project != "scripted-full" or not all(
            re.fullmatch(r"sha256:[a-f0-9]{64}", pin) for pin in images.values()
        ):
            raise E2eContractError("invalid_document_images")
        controls.update(images)
    option = "E2E_DOCUMENT_HANGUL_IMPORT"
    if option in os.environ:
        if not all(images.values()) or os.environ[option] != "disabled":
            raise E2eContractError("invalid_hangul_import")
        controls[option] = "disabled"
    print_image = "E2E_DOCUMENT_PRINT_IMAGE"
    if print_image in os.environ:
        if not all(images.values()) or not re.fullmatch(
            r"sha256:[a-f0-9]{64}", os.environ[print_image]
        ):
            raise E2eContractError("invalid_document_print_image")
        controls[print_image] = os.environ[print_image]
    pdf_option = "E2E_DOCUMENT_HANGUL_PDF"
    if pdf_option in os.environ:
        if not all(images.values()) or os.environ[pdf_option] != "enabled":
            raise E2eContractError("invalid_hangul_pdf")
        controls[pdf_option] = "enabled"
    charts = "E2E_DOCUMENT_SHEET_CHARTS"
    if charts in os.environ:
        if not all(images.values()) or os.environ[charts] != "enabled":
            raise E2eContractError("invalid_sheet_charts")
        controls[charts] = "enabled"
    word = "E2E_DOCUMENT_WORD"
    if word in os.environ:
        if project != "scripted-full" or os.environ[word] != "enabled":
            raise E2eContractError("invalid_document_word")
        controls[word] = "enabled"
    slides = "E2E_DOCUMENT_SLIDES"
    if slides in os.environ:
        if project != "scripted-full" or os.environ[slides] != "enabled":
            raise E2eContractError("invalid_document_slides")
        controls[slides] = "enabled"
    protected = os.environ.get("E2E_PROTECTED_HTTPS")
    if project == "scripted-protected-webkit" or protected is not None:
        if protected != "1" or project not in {
            "scripted-full",
            "scripted-protected-webkit",
        }:
            raise E2eContractError("invalid_protected_https")
        origin = "https://127.0.0.1:8443"
        controls.update(
            {
                "E2E_PROTECTED_HTTPS": "1",
                "E2E_BASE_URL": origin,
                "E2E_API_BASE_URL": origin,
                "CORS_ALLOWED_ORIGINS": origin,
                "NEXT_PUBLIC_API_BASE_URL": origin,
                "COOKIE_SECURE": "true",
                "DEPLOYMENT_MODE": "multi_tenant",
                "DOCUMENT_READ_V2": "true",
                "ARTIFACT_REVISIONS": "true",
                "DOCUMENT_RANGE_TOOLS": "true",
                "DOCUMENT_PARSE_FORMATS": "docx,pptx,xlsx,hwp,hwpx",
                "E2E_TEST_TIMEOUT_MS": "120000",
            }
        )
    return controls


def build_lane_environment(
    lane: Lane, project: Project, dsns: E2eDsns, run_root: Path
) -> dict[str, str]:
    allowed = {
        "PATH",
        "HOME",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "TZ",
        "USER",
        "LOGNAME",
    }
    env = {key: value for key, value in os.environ.items() if key in allowed}
    frontend_port, backend_port = lane_ports(lane)
    env.update(
        {
            "TZ": "UTC",
            "MOLDY_DISABLE_ENV_FILE": "true",
            "MOLDY_GATE_PYTHON": sys.executable,
            "PYTHON_DOTENV_DISABLED": "1",
            "MOLDY_TEST_RUN_ROOT": str(run_root),
            "MOLDY_BACKEND_SOURCE_ROOT": str(REPO_ROOT / "backend"),
            "DATABASE_URL": dsns.async_url,
            "DATABASE_URL_SYNC": dsns.sync_url,
            "INTEGRATION_DATABASE_URL": dsns.integration_url,
            "E2E_LANE": lane,
            "E2E_PROJECT": project,
            "E2E_WORKERS": "1",
            "E2E_RETRIES": "0",
            "PW_REUSE_EXISTING_SERVER": "0",
            "E2E_FRONTEND_PORT": str(frontend_port),
            "E2E_BACKEND_PORT": str(backend_port),
            "E2E_SEED_USER_ENABLED": "true",
            "ACCOUNT_MAIL_SIGNUP_ENABLED": "false",
            "E2E_USER_EMAIL": "seoyun.kim@example.com",
            "E2E_USER_PASSWORD": secrets.token_urlsafe(24),
            "ENCRYPTION_KEYS": secrets.token_hex(32),
            "JWT_SECRET": secrets.token_urlsafe(48),
            "RATE_LIMIT_ENABLED": "false",
            "E2E_TEST_HELPERS_ENABLED": "true",
            "CHECKPOINTER_POOL_MIN_SIZE": "1",
            "CHECKPOINTER_POOL_MAX_SIZE": "2",
            "E2E_AUTH_STATE_PATH": str(run_root / "frontend/auth" / project / f"{lane}-user.json"),
            "E2E_NEXT_BUILD_DIR": str(run_root / "frontend/.next" / project),
            "E2E_RESULTS_DIR": str(run_root / "frontend/test-results" / project),
            "PLAYWRIGHT_JUNIT_OUTPUT_NAME": str(
                run_root / "frontend/test-results" / project / "junit.xml"
            ),
            "E2E_SCRIPTED_MODEL_ENABLED": "true" if lane == "scripted" else "false",
        }
    )
    if lane == "scripted":
        env["MCP_GATEWAY_ENABLED"] = "false"
    if lane == "scripted" and os.environ.get("CI"):
        env["E2E_TIME_LIMIT_MINUTES"] = str(CI_TIME_LIMIT_MINUTES)
    pin = REPO_ROOT / "docker/skill-sandbox/e2e-image.id"
    skill_projects = {"scripted-full", "scripted-capture", "scripted-protected-webkit"}
    if project in skill_projects and pin.is_file():
        image = pin.read_text().strip()
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            raise E2eContractError("invalid_skill_sandbox_image")
        env["SKILL_SANDBOX_IMAGE"] = image
    env.update(_optional_frontend_controls(project))
    return env
