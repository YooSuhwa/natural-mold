"""The required Korean detector may receive text only at the pinned installation."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from uuid import uuid4

import httpcore
import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.platform_scope import PlatformScope
from app.config import settings
from app.conversation_gate import ingress, korean_detector
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import CompanyMinimum, Direction, GatePolicy
from app.credentials import service as credential_service
from app.credentials.creation import CredentialCreation
from app.database import platform_session
from app.guardrails.detectors import Finding
from app.models.credential import Credential
from app.models.guardrail_model_setting import GuardrailModelSetting
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES
from tests.sqlite_test_engine import TestSession

TEXT = "담당자 별빛목화 확인"
NAME = "별빛목화"
SIDECAR = "http://pii-detector:8095"
TEST_TOKEN = "detector-test-token"
type Handler = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]
type InstallWire = Callable[..., list[httpx.Request]]


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> InstallWire:
    monkeypatch.setattr(settings, "guardrail_pii_model_url", SIDECAR)
    monkeypatch.setattr(settings, "guardrail_pii_model_api_key", TEST_TOKEN)
    client_factory = korean_detector.outbound_http_client
    settings_session_open = False

    @asynccontextmanager
    async def settings_session() -> AsyncIterator[AsyncSession]:
        nonlocal settings_session_open
        async with platform_session("guardrail.model_settings", maker=TestSession) as session:
            settings_session_open = True
            try:
                yield session
            finally:
                settings_session_open = False

    monkeypatch.setattr(korean_detector, "guardrail_metadata_session", settings_session)

    def install(handler: Handler, health: httpx.Response | None = None) -> list[httpx.Request]:
        seen: list[httpx.Request] = []

        async def record(request: httpx.Request) -> httpx.Response:
            assert not settings_session_open
            seen.append(request)
            if request.method == "GET" and request.url.path == "/healthz":
                return health or httpx.Response(200, json={"model": korean_detector.MODEL_ID})
            response = handler(request)
            if isinstance(response, httpx.Response):
                return response
            return await response

        def client(**kwargs) -> httpx.AsyncClient:
            assert kwargs["environment_proxies"] is False
            return client_factory(**{**kwargs, "transport": httpx.MockTransport(record)})

        monkeypatch.setattr(korean_detector, "outbound_http_client", client)
        return seen

    return install


def _success(_request: httpx.Request) -> httpx.Response:
    start = TEXT.index(NAME)
    span = {"entity": "PERSON", "start": start, "end": start + len(NAME), "score": 0.97}
    return httpx.Response(200, json={"model": korean_detector.MODEL_ID, "results": [[span]]})


@pytest.mark.parametrize("direction", ["ingress", "egress"])
async def test_model_only_span_is_protected_in_each_direction(
    db: AsyncSession, wire: InstallWire, direction: Direction
) -> None:
    seen = wire(_success)
    version = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    policy = GatePolicy(uuid4(), "enforce", required_detector="kr_model", detector_version=version)

    safe = await ingress.inspect_text(policy, TEXT, direction=direction)

    assert safe == TEXT.replace(NAME, "[이름]")
    [probe, request] = seen
    assert probe.method == "GET" and str(probe.url) == f"{SIDECAR}/healthz"
    assert probe.content == b"" and "authorization" not in probe.headers
    assert request.method == "POST"
    assert str(request.url) == f"{SIDECAR}/detect"
    assert json.loads(request.content) == {"texts": [TEXT]}
    assert request.headers["authorization"] == f"Bearer {TEST_TOKEN}"
    assert request.headers["x-moldy-required-detector"] == korean_detector.MODEL_ID
    assert NAME not in version and TEST_TOKEN not in version


async def test_legacy_assisted_pin_keeps_its_local_rules_and_sidecar_origin(
    db: AsyncSession, wire: InstallWire, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = {"model": korean_detector.MODEL_ID, "results": [[]]}
    seen = wire(lambda _: httpx.Response(200, json=result))
    digest = "d4f02b9e51ca97eff306bf73691bc991c495272167f603d6fae75bf690ab271b"
    legacy_pin = f"ko-pii-1.15.2+schift-v7-9d9bc145/v1:{digest}"
    new_pin = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    previous_pin = f"ko-pii-1.15.2+schift-v7-9d9bc145/v2:{digest}"
    assert new_pin == f"ko-pii-1.15.2+schift-v7-9d9bc145/v3:{digest}"
    assert korean_detector.uses_contextual_name_rules(previous_pin)
    assert not korean_detector.uses_contextual_name_rules(legacy_pin)
    assert korean_detector.uses_contextual_name_rules(new_pin)
    assert await korean_detector.required_detector_ready(legacy_pin)
    assert await korean_detector.required_detector_ready(new_pin)
    assert await korean_detector.required_detector_ready(previous_pin)
    assert [r.url.path for r in seen] == ["/healthz", "/detect"] * 3

    seen.clear()
    monkeypatch.setattr(settings, "guardrail_pii_model_url", "http://127.0.0.1:8102")
    for pin in (legacy_pin, previous_pin, new_pin):
        with pytest.raises(GateRejected) as rejected:
            await korean_detector.required_findings(TEXT, pin)
        assert rejected.value.reason is GateReason.DETECTOR_UNAVAILABLE
    assert seen == []


async def test_company_block_applies_to_additional_kr_rule_even_when_healthy_model_misses(
    db: AsyncSession, wire: InstallWire, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire(lambda _: httpx.Response(200, json={"model": korean_detector.MODEL_ID, "results": [[]]}))
    version = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    locked = CompanyMinimum("ingress", ("kr_model",), ("PERSON",), "block")
    policy = GatePolicy(
        uuid4(),
        "observe",
        required_detector="kr_model",
        detector_version=version,
        minimums=(locked,),
    )
    start = TEXT.index(NAME)
    monkeypatch.setattr(
        ingress, "detect", lambda *_: [Finding("PERSON", start, start + len(NAME), 1, "kr")]
    )
    with pytest.raises(GateRejected) as rejected:
        await ingress.inspect_text(policy, TEXT)
    assert rejected.value.reason is GateReason.POLICY_BLOCKED


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(503, text=NAME),
        httpx.Response(200, content=NAME.encode()),
        httpx.Response(307, headers={"Location": "https://elsewhere.invalid/detect"}),
        httpx.Response(200, json={"model": "other-revision", "results": [[]]}),
    ],
    ids=["offline", "malformed-json", "redirect", "wrong-model"],
)
async def test_incomplete_required_scan_cannot_fall_back_or_echo_the_response(
    db: AsyncSession, wire: InstallWire, caplog: pytest.LogCaptureFixture, reply: httpx.Response
) -> None:
    seen = wire(lambda _: reply)
    version = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    with pytest.raises(GateRejected) as rejected:
        await korean_detector.required_findings(TEXT, version)

    assert rejected.value.reason is GateReason.DETECTOR_UNAVAILABLE
    assert rejected.value.status == 503 and rejected.value.details == {"retryable": True}
    assert NAME not in str(rejected.value) and NAME not in caplog.text
    assert [request.url.path for request in seen] == ["/healthz", "/detect"]
    assert all(request.url.host == "pii-detector" for request in seen)


@pytest.mark.parametrize(
    "health",
    [
        httpx.Response(503, json={"error": "model_missing"}),
        httpx.Response(200, json={"model": "other-revision"}),
        httpx.Response(307, headers={"Location": "https://elsewhere.invalid/healthz"}),
    ],
    ids=["not-ready", "wrong-model", "redirect"],
)
async def test_unverified_model_never_receives_the_text(
    db: AsyncSession, wire: InstallWire, health: httpx.Response
) -> None:
    seen = wire(_success, health=health)
    version = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    with pytest.raises(GateRejected) as rejected:
        await korean_detector.required_findings(TEXT, version)
    assert rejected.value.reason is GateReason.DETECTOR_UNAVAILABLE
    [probe] = seen
    assert probe.method == "GET" and str(probe.url) == f"{SIDECAR}/healthz"
    assert probe.content == b""


@pytest.mark.parametrize(
    "results",
    [
        [],
        [[{"entity": "PERSON", "start": False, "end": 1, "score": 1}]],
        [[{"entity": "PERSON", "start": 0, "end": len(TEXT) + 1, "score": 1}]],
        [[{"entity": "PERSON", "start": 0, "end": 1, "score": -0.1}]],
        [[{"entity": NAME, "start": 0, "end": 1, "score": 1}]],
    ],
    ids=["wrong-count", "bool-offset", "out-of-bounds", "invalid-score", "unrecognized-label"],
)
async def test_invalid_model_finding_is_never_treated_as_an_empty_result(
    db: AsyncSession, wire: InstallWire, results: list
) -> None:
    payload = {"model": korean_detector.MODEL_ID, "results": results}
    wire(lambda _: httpx.Response(200, json=payload))
    version = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    with pytest.raises(GateRejected) as rejected:
        await korean_detector.required_findings(TEXT, version)
    assert rejected.value.reason is GateReason.DETECTOR_UNAVAILABLE


async def test_required_scan_uses_one_deadline_for_the_inference(
    db: AsyncSession, wire: InstallWire, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = asyncio.get_running_loop()
    clock = loop.time

    async def stall(_request: httpx.Request) -> httpx.Response:
        monkeypatch.setattr(loop, "time", lambda: clock() + 30)
        await asyncio.Event().wait()
        pytest.fail("a stalled detector answered")

    seen = wire(stall)
    version = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    monkeypatch.setattr(ingress, "INSPECTION_TIMEOUT_SECONDS", 1)
    policy = GatePolicy(uuid4(), "enforce", required_detector="kr_model", detector_version=version)
    with pytest.raises(GateRejected) as rejected:
        await ingress.inspect_text(policy, TEXT)
    assert rejected.value.reason is GateReason.TIMEOUT
    assert rejected.value.status == 503
    assert [request.method for request in seen] == ["GET", "POST"]


async def test_readiness_exercises_strict_inference_and_tracks_recovery(
    db: AsyncSession, wire: InstallWire
) -> None:
    healthy = False

    def inference(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content) == {"texts": [korean_detector.PROBE_TEXT]}
        assert request.headers["x-moldy-required-detector"] == korean_detector.MODEL_ID
        if not healthy:
            return httpx.Response(503)
        return httpx.Response(200, json={"model": korean_detector.MODEL_ID, "results": [[]]})

    seen = wire(inference)
    version = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    assert not await korean_detector.required_detector_ready(korean_detector.NOT_AVAILABLE)
    assert not seen
    assert not await korean_detector.required_detector_ready(version)
    healthy = True
    assert await korean_detector.required_detector_ready(version)
    assert [r.url.path for r in seen] == ["/healthz", "/detect", "/healthz", "/detect"]


async def test_readiness_only_pauses_direction_with_unconfigured_mandatory_pack() -> None:
    policy = GatePolicy(
        uuid4(), "enforce", minimums=(CompanyMinimum("egress", ("kr_model",), None, "redact"),)
    )
    assert policy.supports_inspection("ingress")
    assert await ingress.inspect_text(policy, "Hello", direction="ingress") == "Hello"
    assert policy.path_status("web_output", required_detector_ready=None) == "paused"
    with pytest.raises(GateRejected) as rejected:
        await ingress.inspect_text(policy, "Hello", direction="egress")
    assert rejected.value.reason is GateReason.DETECTOR_UNAVAILABLE


@pytest.mark.parametrize(
    ("enabled", "url"),
    [
        (False, SIDECAR),
        (True, "https://external.invalid"),
        (True, "http://user@127.0.0.1:8095"),
        (True, "http://127.0.0.1:8095/extra"),
        (True, "http://127.0.0.1:8095?query=1"),
    ],
    ids=["disabled", "external", "userinfo", "path", "query"],
)
async def test_ineligible_saved_service_cannot_send_to_its_address_or_use_the_environment(
    db: AsyncSession, wire: InstallWire, enabled: bool, url: str
) -> None:
    seen = wire(_success)
    previous = await korean_detector.pinned_detector_version(db)
    db.add(GuardrailModelSetting(id=1, enabled=enabled, url=url))
    await db.commit()
    version = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    assert version == korean_detector.NOT_AVAILABLE and version != previous
    for pin in (version, previous):
        with pytest.raises(GateRejected) as rejected:
            await korean_detector.required_findings(TEXT, pin)
        assert rejected.value.reason is GateReason.DETECTOR_UNAVAILABLE
    assert seen == []


async def test_configuration_outage_never_reuses_a_previous_or_environment_setting(
    db: AsyncSession, wire: InstallWire, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = wire(_success)
    version = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    await korean_detector.required_findings(TEXT, version)
    seen.clear()

    def unavailable() -> None:
        raise RuntimeError(NAME)

    monkeypatch.setattr(korean_detector, "guardrail_metadata_session", unavailable)
    with pytest.raises(GateRejected) as rejected:
        await korean_detector.required_findings(TEXT, version)
    assert rejected.value.reason is GateReason.DETECTOR_UNAVAILABLE
    assert NAME not in str(rejected.value)
    assert seen == []


async def test_oversized_input_is_rejected_before_contacting_detector(
    db: AsyncSession, wire: InstallWire
) -> None:
    seen = wire(_success)
    version = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    policy = GatePolicy(uuid4(), "enforce", required_detector="kr_model", detector_version=version)
    with pytest.raises(GateRejected) as rejected:
        await ingress.inspect_text(policy, "가" * (MAX_QUEUE_INPUT_BYTES // 3 + 1))
    assert rejected.value.reason is GateReason.LIMIT_EXCEEDED
    assert seen == []


async def test_same_model_uses_rotated_auth_without_invalidating_completed_inspection(
    db: AsyncSession, wire: InstallWire, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def credential(token: str) -> Credential:
        return await credential_service.create(
            db, CredentialCreation("http_bearer", "sidecar", {"token": token}), PlatformScope()
        )

    seen = wire(_success)
    with monkeypatch.context() as m:
        m.setattr(korean_detector, "environment", lambda: pytest.fail("read the transport key"))
        environment_pin = await korean_detector.pinned_detector_version(db, lock=True)
    assert seen == []
    old, new = await credential("fixture-before"), await credential("fixture-after")
    new_id = new.id
    row = GuardrailModelSetting(id=1, enabled=True, url=SIDECAR, credential_id=old.id)
    db.add(row)
    await db.commit()
    before = await korean_detector.pinned_detector_version(db)
    assert before == environment_pin
    await db.rollback()
    await korean_detector.required_findings(TEXT, before)
    assert seen[-1].headers["Authorization"] == "Bearer fixture-before"

    saved = await db.get(GuardrailModelSetting, 1)
    assert saved is not None
    saved.credential_id = new_id
    await db.commit()
    calls = len(seen)
    assert await korean_detector.pinned_detector_version(db, lock=True) == before
    assert len(seen) == calls
    await db.rollback()
    await korean_detector.required_findings(TEXT, before)
    assert seen[-1].headers["Authorization"] == "Bearer fixture-after"


async def test_superseded_pin_is_checked_before_sending_to_a_new_local_service(
    db: AsyncSession, wire: InstallWire
) -> None:
    seen = wire(_success)
    row = GuardrailModelSetting(id=1, enabled=True, url="http://127.0.0.1:8101")
    db.add(row)
    await db.commit()
    before = await korean_detector.pinned_detector_version(db)
    row.url = "http://127.0.0.1:8102"
    await db.commit()
    after = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    assert before != after
    with pytest.raises(GateRejected):
        await korean_detector.required_findings(TEXT, before)
    assert seen == []
    [finding] = await korean_detector.required_findings(TEXT, after)
    assert finding.pack == "kr_model" and TEXT[finding.start : finding.end] == NAME
    assert [str(request.url) for request in seen] == [
        "http://127.0.0.1:8102/healthz",
        "http://127.0.0.1:8102/detect",
    ]


async def test_only_private_sidecar_addresses_are_dialed_after_dns_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    public = "93.184.216.34"
    link_local = "169.254.1.1"
    private = "172.18.0.4"
    resolver = AsyncMock(side_effect=[[public, link_local, private], [public, link_local]])
    monkeypatch.setattr(korean_detector, "system_resolver", resolver)
    sockets = AsyncMock(spec=httpcore.AsyncNetworkBackend)
    network = korean_detector._SidecarNetwork(inner=sockets)

    await network.connect_tcp("pii-detector", 8095)
    sockets.connect_tcp.assert_awaited_once_with(private, 8095, None)
    sockets.reset_mock()
    with pytest.raises(GateRejected) as rejected:
        await network.connect_tcp("pii-detector", 8095)
    assert rejected.value.reason is GateReason.DETECTOR_UNAVAILABLE
    sockets.connect_tcp.assert_not_called()
