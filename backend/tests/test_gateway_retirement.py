"""Retired migration switches must not reintroduce a second dispatch path."""

from pathlib import Path

from tests.app_sources import app_sources, app_sources_with


def test_the_retired_gateway_switches_are_gone() -> None:
    switches = {
        "LLM_GATEWAY_CALLERS",
        "TOOL_GATEWAY_EXECUTORS",
        "TOOL_CALL_NAMES_STORED",
        "APPROVAL_GRANTS_ENFORCED",
        "CONNECTION_PROFILES_ENABLED",
        "LLM_ROUTE_HEALTH_ENABLED",
    }
    root = Path(__file__).resolve().parents[2]
    names = switches | {key.lower() for key in switches}
    inputs = dict(app_sources_with(names))
    for path in (root / "backend/.env.example", root / "docker-compose.yml"):
        inputs[str(path.relative_to(root))] = path.read_text()
    retired = {
        path: found
        for path, source in inputs.items()
        if (found := sorted(name for name in names if name in source))
    }
    assert not retired, f"전환을 마친 경로의 설정과 분기를 제거하세요. {retired}"


def test_retired_model_modules_and_retry_hooks_are_gone() -> None:
    retired = {
        "model_fallback_factory",
        "direct_stream_retry",
        "studio_retry",
        "DirectStreamRetryMiddleware",
        "RefusalAwareFallbackMiddleware",
        "create_chat_model_with_fallback",
        "_moldy_stream_retry_origin",
    }
    found = {module for module in app_sources() if Path(module).stem in retired}
    found.update(module for module, _ in app_sources_with(retired))
    assert not found, f"예전 모델 생성과 재전송 진입점을 제거하세요. {sorted(found)}"
