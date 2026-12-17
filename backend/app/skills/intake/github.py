"""Public GitHub intake. Only server-derived HTTPS URLs, immutable commit archives."""

import asyncio
import hashlib
import io
import json
import re
import stat
import time
import zipfile
from collections import deque
from datetime import timedelta
from urllib.parse import quote, unquote, urlsplit
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select

from app.authz import registration
from app.authz.execution_mode import bind_org
from app.authz.private_actor import require_private_actor
from app.config import settings
from app.exceptions import AppError
from app.models.skill_intake import SkillIntake
from app.outbound.client import outbound_http_client
from app.services.execution_contract.identity import digest
from app.skills.package_hash import PackageHashError, canonical_path

from . import policy, workflow
from .evidence import now, scope, stage, utc

requests = deque()
LIMIT = 200_000_000


class GitHub(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(max_length=2048)
    external_consent: StrictBool
    path: str | None = None
    ref: str | None = None


class SkillFolderSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    commit: str = Field(pattern="^[a-f0-9]{40}$")
    path: str


def invalid():
    return AppError("invalid_source", "공개 GitHub 저장소의 주소와 스킬 경로를 확인해 주세요.", 422)


def parse(url):
    parsed = urlsplit(url)
    parts = unquote(parsed.path).strip("/").split("/")
    if (
        parsed.scheme != "https"
        or parsed.netloc != "github.com"
        or parsed.query
        or parsed.fragment
        or len(parts) < 2
        or not all(re.fullmatch(r"[\w.-]+", p, re.ASCII) for p in parts[:2])
        or any(p in ("", ".", "..") or "\\" in p or "%" in p for p in parts)
        or len(parts) > 2
        and (
            len(parts) < 4
            or parts[2] not in ("tree", "blob")
            or parts[2] == "blob"
            and parts[-1] != "SKILL.md"
        )
    ):
        raise invalid()
    return "/".join(parts[:2]).lower(), parts[3:]


def redirect_targets(url):
    archive = re.fullmatch(
        r"https://codeload\.github\.com/([\w.-]+/[\w.-]+)/zip/([a-f0-9]{40})", url, re.ASCII
    )
    if not archive:
        # A metadata or ref lookup must never move to a different repository or ref.
        return {url}
    repo, sha = archive.groups()
    return {
        url,
        f"https://codeload.github.com/{repo}/legacy.zip/{sha}",
        f"https://github.com/{repo}/archive/{sha}.zip",
        f"https://api.github.com/repos/{repo}/zipball/{sha}",
    }


def count_request():
    current = time.monotonic()
    while requests and requests[0] < current - 3600:
        requests.popleft()
    if len(requests) >= 1000:
        raise AppError("rate_limit", "잠시 후 다시 시도해 주세요.", 429)
    requests.append(current)


async def fetch(url, limit=1024**2):
    allowed = redirect_targets(url)
    try:
        async with asyncio.timeout(60):
            for hop in range(4):
                count_request()
                async with (
                    outbound_http_client(
                        https_only=True,
                        ssrf_guard=True,
                        follow_redirects=False,
                        environment_proxies=False,
                        headers={"Accept-Encoding": "identity"},
                    ) as client,
                    client.stream("GET", url) as response,
                ):
                    if response.is_redirect:
                        destination = response.headers.get("location")
                        if not destination or destination not in allowed or hop == 3:
                            raise invalid()
                        url = destination
                        continue
                    if (
                        response.status_code == 429
                        or response.status_code == 403
                        and response.headers.get("x-ratelimit-remaining") == "0"
                    ):
                        raise AppError(
                            "rate_limit",
                            "GitHub 요청 한도를 초과했습니다.",
                            429,
                            details={"retry_after": response.headers.get("retry-after", "60")[:12]},
                        )
                    if response.status_code == 422 and "/commits/" in url:
                        raise AppError("source_missing", "해당 버전을 찾을 수 없습니다.", 422)
                    if response.status_code == 404:
                        raise AppError("source_missing", "공개 버전을 찾을 수 없습니다.", 404)
                    if (
                        response.status_code != 200
                        or response.headers.get("content-encoding", "identity") != "identity"
                    ):
                        raise AppError("source_denied", "공개 저장소에 접근할 수 없습니다.", 403)
                    buf = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(buf) + len(chunk) > limit:
                            raise AppError(
                                "package_too_large", "저장소 크기 한도를 초과했습니다.", 413
                            )
                        buf.extend(chunk)
                    return bytes(buf)
        raise invalid()
    except (TimeoutError, httpx.HTTPError):
        raise AppError("source_unavailable", "저장소를 다시 확인해 주세요.", 502) from None


async def metadata(url):
    raw = await fetch(url)
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except (ValueError, RecursionError):
        pass
    raise AppError("source_unavailable", "저장소 정보를 다시 확인해 주세요.", 502)


async def public(rules, repo):
    if not rules.accepts("github") or (
        rules.github_scope == "listed"
        and not settings.personal_docker
        and not {repo, repo.split("/")[0] + "/*"}.intersection(
            v.lower() for v in rules.repositories
        )
    ):
        raise AppError("source_disabled", "허용된 공개 저장소를 선택해 주세요.", 403)
    data = await metadata(f"https://api.github.com/repos/{repo}")
    name, branch = data.get("full_name"), data.get("default_branch")
    if data.get("private") is not False or not isinstance(name, str) or name.lower() != repo:
        raise invalid()
    if not isinstance(branch, str) or not branch.strip():
        raise AppError("source_unavailable", "저장소의 기본 브랜치를 확인할 수 없습니다.", 502)
    return branch


async def resolve(rules, data):
    repo, tail = parse(data.url)
    default = await public(rules, repo)
    if data.ref and tail and tail[: len(data.ref.split("/"))] != data.ref.split("/"):
        raise invalid()
    refs = (
        [data.ref]
        if data.ref
        else ["/".join(tail[:i]) for i in range(1, min(len(tail), 3) + 1)] or [default]
    )
    found = []
    for ref in refs:
        if any(k in ("", ".", "..") for k in ref.split("/")):
            raise invalid()
        try:
            obj = await metadata(
                f"https://api.github.com/repos/{repo}/commits/{quote(ref, safe='')}"
            )
        except AppError as exc:
            if exc.status == 404 or (exc.status == 422 and exc.code == "source_missing"):
                continue
            raise
        sha = obj.get("sha")
        if not isinstance(sha, str) or not re.fullmatch("[a-f0-9]{40}", sha):
            raise invalid()
        parts = tail[len(ref.split("/")) :]
        sub = "/".join(parts[:-1] if parts[-1:] == ["SKILL.md"] else parts)
        found.append({"repo": repo, "commit": sha, "prefix": sub})
    if len(found) != 1:
        raise AppError("ambiguous_ref", "브랜치나 태그를 정확히 입력해 주세요.", 422)
    return found[0]


def archive(raw, prefix, selected=None):
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            if len(z.infolist()) > 50000:
                raise invalid()
            files = {}
            roots = set()
            for info in z.infolist():
                if info.is_dir():
                    continue
                name = canonical_path(info.filename)
                top, _, rel = name.partition("/")
                roots.add(top)
                if (
                    not rel
                    or len(roots) > 1
                    or rel in files
                    or info.flag_bits & 1
                    or stat.S_ISLNK(info.external_attr >> 16)
                ):
                    raise invalid()
                files[rel] = info
            choices = sorted(
                {
                    path.rpartition("/")[0] or "."
                    for path in files
                    if path.split("/")[-1] == "SKILL.md"
                    and (not prefix or path.startswith(prefix + "/"))
                }
            )
            if not 1 <= len(choices) <= 100 or selected is not None and selected not in choices:
                raise invalid()
            if selected is None and len(choices) > 1:
                return choices, None
            folder = selected or choices[0]
            start = "" if folder == "." else folder + "/"
            members = [
                (name[len(start) :], v) for name, v in files.items() if name.startswith(start)
            ]
            if (
                len(members) > settings.skill_max_package_files
                or sum(i.file_size for _, i in members) > settings.skill_max_package_bytes
            ):
                raise invalid()
            return [folder], workflow.pack((n, z.read(i)) for n, i in members)
    except (zipfile.BadZipFile, PackageHashError, ValueError, RuntimeError, NotImplementedError):
        raise invalid() from None


async def receive(db, ctx, key, data):
    if not data.external_consent:
        raise AppError("consent_required", "GitHub 조회에 먼저 동의해 주세요.", 409)
    await require_private_actor(db, ctx)
    await bind_org(db, ctx.tenant_id, ctx.org_id)
    rules = await policy.current(db, ctx.tenant_id)
    request = digest(data.model_dump())
    old = await db.scalar(select(SkillIntake).filter_by(**scope(ctx), key=digest(["submit", key])))
    if old:
        if old.source != "github" or old.source_ref.get("request") != request:
            raise workflow.conflict()
        return old
    recent = list(
        await db.scalars(
            select(SkillIntake)
            .filter_by(**scope(ctx), source="github")
            .where(SkillIntake.created_at >= now() - timedelta(hours=1))
        )
    )
    if len(recent) >= 10:
        raise AppError("rate_limit", "한 시간에 최대 10건까지 접수할 수 있습니다.", 429)
    await registration.admit(db, ctx, "skill")
    ref = await resolve(rules, data)
    for item in recent:
        if (
            item.state not in workflow.CLOSED
            and utc(item.expires_at) > now()
            and all(item.source_ref.get(k) == v for k, v in ref.items())
            and (not data.path or item.source_ref.get("path") == data.path)
        ):
            return item
    raw = await download(ref)
    choices, package = await asyncio.to_thread(archive, raw, ref["prefix"], data.path)
    ref.update(request=request, checksum=hashlib.sha256(raw).hexdigest())
    if package is not None:
        return await workflow.submit(
            db, ctx, key, "github", package, ref={**ref, "path": choices[0]}
        )
    row = SkillIntake(
        id=uuid4(),
        **scope(ctx),
        source="github",
        source_ref={**ref, "candidates": choices},
        state="selecting",
        expires_at=now() + timedelta(hours=1),
        key=digest(["submit", key]),
        body_digest=request,
        content_hash=digest(choices),
        profile_digest=digest(ref),
    )
    db.add(row)
    await db.flush()
    cache = stage(row).parent / "source.zip"
    await asyncio.to_thread(cache.parent.mkdir, parents=True, mode=0o700)
    await asyncio.to_thread(cache.write_bytes, raw)
    await db.commit()
    return row


async def download(ref):
    return await fetch(f"https://codeload.github.com/{ref['repo']}/zip/{ref['commit']}", LIMIT)


async def choose(db, ctx, row, data, key):
    ref = row.source_ref
    if row.source != "github" or data.commit != ref.get("commit") or utc(row.expires_at) <= now():
        raise workflow.conflict()
    if row.state != "selecting":
        if data.path == ref.get("path") and ref.get("selection") == digest(key):
            return row
        raise workflow.conflict()
    if data.path not in ref["candidates"]:
        raise invalid()
    await registration.admit(db, ctx, "skill")
    await public(await policy.current(db, ctx.tenant_id), ref["repo"])
    cache = stage(row).parent / "source.zip"
    try:
        raw = await asyncio.to_thread(cache.read_bytes)
    except FileNotFoundError:
        try:
            raw = await download(ref)
        except AppError as exc:
            if exc.code == "source_missing":
                raise workflow.conflict() from None
            raise
    if hashlib.sha256(raw).hexdigest() != ref["checksum"]:
        raise workflow.conflict()
    _, package = await asyncio.to_thread(archive, raw, ref["prefix"], data.path)
    if package is None:
        raise invalid()
    selected = await workflow.submit(
        db,
        ctx,
        key,
        "github",
        package,
        ref={**ref, "path": data.path, "selection": digest(key)},
        pending=row,
    )
    try:
        await asyncio.to_thread(cache.unlink, missing_ok=True)
    except OSError:
        import logging

        logging.getLogger(__name__).warning("Deferred selection cache cleanup for %s", row.id)
    return selected
