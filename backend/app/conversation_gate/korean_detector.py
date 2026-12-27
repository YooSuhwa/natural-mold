"""Required Schift detection at the operator-selected installation-local sidecar."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import re
from typing import Final
from urllib.parse import urlsplit

import httpx
from ko_pii.labels import ALL_LABELS
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy import text as sql_text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import (
    LEGACY_LOCAL_DETECTOR_VERSION,
    LOCAL_DETECTOR_VERSION,
    PREVIOUS_LOCAL_DETECTOR_VERSION,
)
from app.database import guardrail_metadata_session
from app.guardrails.detectors import Finding, rrn_fallback
from app.guardrails.model_settings import (
    PROBE_TEXT,
    ModelService,
    bearer_token,
    environment,
    invalid_url_reason,
)
from app.models.guardrail_model_setting import SINGLETON_ID, GuardrailModelSetting
from app.outbound.client import outbound_http_client
from app.outbound.transport import PinnedBackend, system_resolver

MODEL_ID: Final = "schift-io/schift-ko-pii-v7@9d9bc145"
NOT_AVAILABLE: Final = "kr_model-unavailable"
_LEGACY_STRICT_BUNDLE = "ko-pii-1.15.2+schift-v7-9d9bc145/v1"
_PREVIOUS_STRICT_BUNDLE = "ko-pii-1.15.2+schift-v7-9d9bc145/v2"
_STRICT_BUNDLE = "ko-pii-1.15.2+schift-v7-9d9bc145/v3"
_COMPOSE_ORIGIN = "http://pii-detector:8095"
_LOCAL_NETWORKS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)
_MAX_BYTES = 1 << 20
_METADATA_TIMEOUT_SECONDS = 2.0


def _origin(url: str) -> str | None:
    if invalid_url_reason(url) or not url.isascii() or any(ord(c) < 33 for c in url):
        return None
    if url in {_COMPOSE_ORIGIN, _COMPOSE_ORIGIN + "/"}:
        return _COMPOSE_ORIGIN
    parts = urlsplit(url)
    try:
        ip = ipaddress.ip_address(parts.hostname or "")
    except ValueError:
        return None
    if not ip.is_loopback or not parts.port:
        return None
    host = f"[{ip}]" if ip.version == 6 else str(ip)
    canonical = f"{parts.scheme}://{host}:{parts.port}"
    return canonical if url in {canonical, canonical + "/"} else None


class _SidecarNetwork(PinnedBackend):
    """Keep Compose service discovery on its private network, including the actual dial."""

    async def _addresses(self, host: str, port: int) -> list[str]:
        if host != "pii-detector":
            if ipaddress.ip_address(host).is_loopback:
                return [host]
            raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
        addresses = await system_resolver(host, port)
        local = [
            addr
            for addr in addresses
            if any(ipaddress.ip_address(addr) in net for net in _LOCAL_NETWORKS)
        ]
        if not local:
            raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
        return local


def is_legacy_detector_pin(version: str | None) -> bool:
    """Only these two historical pin formats can be executed by a v2 run worker."""
    return _is_pin(version, LEGACY_LOCAL_DETECTOR_VERSION, _LEGACY_STRICT_BUNDLE)


def is_previous_detector_pin(version: str | None) -> bool:
    """A v3 run worker executes these pins, which a release before the v3 rules wrote."""
    return _is_pin(version, PREVIOUS_LOCAL_DETECTOR_VERSION, _PREVIOUS_STRICT_BUNDLE)


def _is_pin(version: str | None, local: str, strict: str) -> bool:
    if version == local:
        return True
    bundle, _, origin_digest = (version or "").partition(":")
    return bundle == strict and re.fullmatch("[0-9a-f]{64}", origin_digest) is not None


def superseded_pins(current: str) -> tuple[str, ...]:
    """The older pins of the same detector that this release still restores and executes."""
    if current == LOCAL_DETECTOR_VERSION:
        return PREVIOUS_LOCAL_DETECTOR_VERSION, LEGACY_LOCAL_DETECTOR_VERSION
    if _is_pin(current, LOCAL_DETECTOR_VERSION, _STRICT_BUNDLE):
        digest = current.partition(":")[2]
        return f"{_PREVIOUS_STRICT_BUNDLE}:{digest}", f"{_LEGACY_STRICT_BUNDLE}:{digest}"
    return ()


def legacy_pin_matches_current_origin(historical: str, current: str) -> bool:
    """Every rule bundle uses the same pinned Schift model at its exact local origin."""
    return ":" in historical and historical in superseded_pins(current)


def uses_contextual_name_rules(version: str) -> bool:
    """The local heuristic is part of both common-only and Schift-assisted pins."""
    return version in (LOCAL_DETECTOR_VERSION, PREVIOUS_LOCAL_DETECTOR_VERSION) or (
        version.startswith((_STRICT_BUNDLE + ":", _PREVIOUS_STRICT_BUNDLE + ":"))
    )


def _version(enabled: bool, url: str, *, bundle: str = _STRICT_BUNDLE) -> str:
    origin = _origin(url) if enabled else None
    return f"{bundle}:{hashlib.sha256(origin.encode()).hexdigest()}" if origin else NOT_AVAILABLE


async def _read_version(db: AsyncSession) -> str:
    row = (
        await db.execute(
            select(GuardrailModelSetting.enabled, GuardrailModelSetting.url).where(
                GuardrailModelSetting.id == SINGLETON_ID
            )
        )
    ).one_or_none()
    if row is not None:
        return _version(row.enabled, row.url)
    url = settings.guardrail_pii_model_url.strip()
    return _version(bool(url), url)


async def pinned_detector_version(db: AsyncSession, *, lock: bool = False) -> str:
    """A lock-time recheck only reads configuration metadata, never credentials or the network."""
    try:
        async with asyncio.timeout(_METADATA_TIMEOUT_SECONDS):
            if db.get_bind().dialect.name != "postgresql":
                return await _read_version(db)
            if lock:
                await db.execute(sql_text("LOCK TABLE guardrail_model_settings IN SHARE MODE"))
            async with guardrail_metadata_session(db) as platform:
                return await _read_version(platform)
    except TimeoutError:
        raise GateRejected(GateReason.TIMEOUT) from None
    except Exception:
        raise GateRejected(GateReason.DETECTOR_UNAVAILABLE) from None


async def current_service() -> ModelService:
    async with guardrail_metadata_session() as db:
        row = await db.get(GuardrailModelSetting, SINGLETON_ID)
        if row is None:
            return environment()
        if not row.enabled or not _origin(row.url):
            raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
        key = settings.guardrail_pii_model_api_key
        if row.credential_id is not None:
            key = await bearer_token(db, row.credential_id)
            if not key:
                raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
        return ModelService(True, row.url, "saved", key)


class _Span(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    entity: str
    start: int = Field(ge=0)
    end: int
    score: float = Field(ge=0, le=1, allow_inf_nan=False)


async def _response(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    headers: dict[str, str],
    content: bytes | None = None,
) -> dict:
    async with client.stream(method, url, headers=headers, content=content) as response:
        if (
            response.status_code != 200
            or response.headers.get("content-type", "").split(";")[0] != "application/json"
            or response.headers.get("content-encoding", "identity") != "identity"
        ):
            raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > _MAX_BYTES:
                raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
            body.extend(chunk)
        payload = json.loads(body)
        if not isinstance(payload, dict) or payload.get("model") != MODEL_ID:
            raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
        return payload


async def required_findings(text: str, version: str) -> list[Finding]:
    """Confirm readiness before releasing text and require complete, typed results."""
    bundle = version.partition(":")[0]
    if bundle not in {_STRICT_BUNDLE, _PREVIOUS_STRICT_BUNDLE, _LEGACY_STRICT_BUNDLE}:
        raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
    try:
        data = json.dumps({"texts": [text]}, ensure_ascii=False, separators=(",", ":")).encode()
        if len(data) > _MAX_BYTES:
            raise GateRejected(GateReason.LIMIT_EXCEEDED)
        timeout = settings.guardrail_pii_model_timeout_seconds
        async with asyncio.timeout(timeout):
            service = await current_service()
            origin = _origin(service.url)
            if not origin or version != _version(service.enabled, service.url, bundle=bundle):
                raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
            headers = {"Accept-Encoding": "identity"}
            async with outbound_http_client(
                timeout=timeout, environment_proxies=False, network_backend=_SidecarNetwork()
            ) as client:
                await _response(client, "GET", origin + "/healthz", headers=headers)
                if service.api_key:
                    headers["Authorization"] = f"Bearer {service.api_key}"
                headers["Content-Type"] = "application/json"
                headers["X-Moldy-Required-Detector"] = MODEL_ID
                result = await _response(
                    client, "POST", origin + "/detect", headers=headers, content=data
                )
        results = result["results"]
        if not isinstance(results, list) or len(results) != 1 or not isinstance(results[0], list):
            raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
        findings = []
        for item in results[0]:
            span = _Span.model_validate(item)
            if (
                span.entity not in ALL_LABELS and span.entity != "SECRET"
            ) or not span.start < span.end <= len(text):
                raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
            findings.append(Finding(span.entity, span.start, span.end, span.score, "kr_model"))
        return findings + rrn_fallback(text, "kr_model")
    except GateRejected:
        raise
    except (TimeoutError, httpx.TimeoutException):
        raise GateRejected(GateReason.TIMEOUT) from None
    except Exception:
        raise GateRejected(GateReason.DETECTOR_UNAVAILABLE) from None


async def required_detector_ready(version: str) -> bool:
    """Check the active admission contract with a fixed synthetic sentence."""
    from app.conversation_gate.ingress import INSPECTION_TIMEOUT_SECONDS

    try:
        async with asyncio.timeout(INSPECTION_TIMEOUT_SECONDS):
            await required_findings(PROBE_TEXT, version)
    except (GateRejected, TimeoutError):
        return False
    return True
