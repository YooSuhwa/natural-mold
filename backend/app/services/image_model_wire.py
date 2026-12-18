"""Strict request and response handling for image model connections."""

import base64
import hashlib
import io
import json
import re
from datetime import date
from pathlib import Path
from typing import Annotated, Any

import httpx
from PIL import Image
from pydantic import BaseModel, Field, SecretStr, TypeAdapter

from app.outbound.client import outbound_http_client
from app.services.execution_contract.identity import ContractError
from app.skills.execution import execution_plans as p

AMOUNT = r"^(0|[1-9][0-9]{0,11})(\.[0-9]{1,8})?$"
Token = Annotated[str, Field(pattern=r"^[A-Za-z0-9._:-]{1,128}$")]
Size = Annotated[str, Field(pattern=r"^[1-9][0-9]{1,3}x[1-9][0-9]{1,3}$")]


def contracts[T: BaseModel](path: str, schema: type[T]) -> list[T]:
    source = Path(path)
    if not source.is_absolute() or not source.is_file():
        return []
    with source.open("rb") as f:
        raw = f.read(1024**2 + 1)
    if len(raw) > 1024**2:
        return []
    json.loads(raw, object_pairs_hook=_unique_fields)
    return TypeAdapter(list[schema]).validate_json(raw)


def _verify_image(data: bytes, mime: str):
    p.require(0 < len(data) <= 20 * 1024**2)
    with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as im:
        p.require(im.get_format_mimetype() == mime and im.width * im.height <= 20_000_000)
        im.verify()


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate fields")
    return obj


async def read_body(response, limit):
    if (
        response.status_code != 200
        or response.headers.get("content-encoding", "identity") != "identity"
    ):
        return {}
    raw = bytearray()
    async for chunk in response.aiter_bytes():
        if len(raw) + len(chunk) > limit:
            return {}
        raw.extend(chunk)
    data = json.loads(raw, object_pairs_hook=_unique_fields)
    return data if isinstance(data, dict) else {}


async def inline_image(response):
    try:
        data = (await read_body(response, 29 * 1024**2)).get("data")
        if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
            encoded = data[0].get("b64_json")
            if isinstance(encoded, str):
                return base64.b64decode(encoded, validate=True)
    except (ValueError, RecursionError, httpx.HTTPError, TimeoutError):
        pass
    return b""


class ImageRequest:
    base_url: str
    model: str
    contract: Any
    secret: SecretStr
    recovery_day: date | None

    def accepts(self, request, files):
        try:
            self._body(request, files)
        except (OSError, ValueError, ContractError, Image.DecompressionBombError, SyntaxError):
            return False
        return True

    def _matches(self, request):
        if (
            self.recovery_day
            or self.contract.lookup_only
            or set(request) != {"url", "model", "prompt", "payload", "references"}
        ):
            return False
        prompt = request["prompt"]
        refs = request["references"]
        if (
            request["model"] != self.model
            or not isinstance(prompt, str)
            or not prompt.strip()
            or not isinstance(refs, list)
            or len(refs) > 4
        ):
            return False
        op = "edits" if refs else "generations"
        if op not in self.contract.operations or request["url"] != self.base_url + "/images/" + op:
            return False
        body = request["payload"]
        if not refs:
            return (
                isinstance(body, dict)
                and body.get("size") in self.contract.sizes
                and body == {"model": self.model, "prompt": prompt, "size": body["size"]}
            )
        if (
            not isinstance(body, list)
            or len(body) != 3 + len(refs)
            or not all(isinstance(part, list) and len(part) == 4 for part in body + refs)
        ):
            return False
        return (
            body[2][3] in self.contract.sizes
            and body[:3]
            == [
                ["model", None, "text/plain", self.model],
                ["prompt", None, "text/plain", prompt],
                ["size", None, "text/plain", body[2][3]],
            ]
            and all(
                part[0] == ("image" if len(refs) == 1 else "image[]")
                and part[2] in ("image/png", "image/jpeg", "image/webp")
                and part[1]
                == f"source-{i}."
                + {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[part[2]]
                and ref[2] == part[3]
                for i, (ref, part) in enumerate(zip(refs, body[3:], strict=True))
            )
        )

    def _body(self, request, files) -> dict[str, Any]:
        p.require(
            self._matches(request)
            and sum(map(len, files.values())) <= 20 * 1024**2
            and list(files) == [r[0] for r in request["references"]]
        )
        body = request["payload"]
        if not files:
            return {"json": body}
        parts = [(name, (None, text, mime)) for name, _, mime, text in body[:3]]
        for data, (name, filename, mime, sha) in zip(files.values(), body[3:], strict=True):
            p.require(hashlib.sha256(data).hexdigest() == sha)
            _verify_image(data, mime)
            parts.append((name, (filename, data, mime)))
        return {"files": parts}

    def _headers(self, key):
        p.require(re.fullmatch("[a-f0-9]{64}", key))
        return {
            "Authorization": "Bearer " + self.secret.get_secret_value(),
            "Idempotency-Key": key,
            "Accept-Encoding": "identity",
        }


def image_client():
    return outbound_http_client(
        https_only=True,
        ssrf_guard=True,
        environment_proxies=False,
        follow_redirects=False,
        timeout=180,
    )
