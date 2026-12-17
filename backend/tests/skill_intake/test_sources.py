import json
from uuid import UUID

import pytest

from app.exceptions import AppError
from app.models.organization import Tenant
from app.skills.intake import github, scanner, workflow
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.skill_intake.test_workflow import KEY, ROOT, TEXT, run_job, safe, setup

SHA = "a" * 40


async def prepare(db, client, monkeypatch, tmp_path):
    await setup(db, client, monkeypatch, tmp_path)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    tenant.settings = {
        **tenant.settings,
        "skill_intake": {
            "mode": "enforce",
            "sources": ["github", "attachment", "existing"],
            "repositories": ["sample/memo"],
        },
    }
    await db.commit()
    monkeypatch.setattr(scanner, "scan", safe)


def test_github_url_scope():
    for url in (
        "http://github.com/a/b",
        "https://github.com@evil/a/b",
        "https://github.com/a/b/blob/main/data",
        "https://github.com/a/b/tree/x/%2e%2e",
    ):
        with pytest.raises(AppError):
            github.parse(url)


async def test_choice(client, db, tmp_path, monkeypatch):
    await prepare(db, client, monkeypatch, tmp_path)
    requests = []

    async def double(url, *args):
        requests.append(url)
        if url.endswith("/memo"):
            return json.dumps(
                {"full_name": "sample/memo", "private": False, "default_branch": "main"}
            ).encode()
        if url.endswith("/commits/main"):
            return json.dumps({"sha": SHA}).encode()
        assert url == "https://codeload.github.com/sample/memo/zip/" + SHA
        return workflow.pack(
            [(f"root/{n}/SKILL.md", TEXT["content"].encode()) for n in ("one", "one-more")]
        )

    monkeypatch.setattr(github, "fetch", double)
    data = {"url": "https://github.com/sample/memo", "external_consent": False}
    assert (await client.post(ROOT + "/github", headers=KEY, json=data)).status_code == 409
    assert not requests
    data["external_consent"] = True
    r = await client.post(ROOT + "/github", headers=KEY, json=data)
    assert r.status_code == 202, r.text
    item = r.json()
    assert item["candidates"] == ["one", "one-more"]
    url = ROOT + "/" + item["id"]
    choice = {"commit": SHA, "path": "one"}
    assert (
        await client.post(url + "/select", headers=KEY, json={**choice, "commit": "b" * 40})
    ).status_code == 409
    r = await client.post(url + "/select", headers=KEY, json=choice)
    assert r.status_code == 202 and r.json()["id"] == item["id"], r.text
    assert not list(tmp_path.rglob("source.zip"))
    replay = await client.post(url + "/select", headers=KEY, json=choice)
    assert replay.status_code == 202 and replay.json()["id"] == item["id"]
    await run_job()
    view = (await client.get(url)).json()
    assert view["source"]["count"] == 1
    result = await client.post(
        url + "/commit",
        headers=KEY,
        json={k: view[k] for k in ("report_digest", "decision_digest")},
    )
    assert result.status_code == 201, result.text
    assert requests[-1].endswith("/memo")
    rescan = await client.post(
        "/api/skills/" + result.json()["skill_id"] + "/inspection/rescan",
        headers={"Idempotency-Key": "scan"},
    )
    assert rescan.status_code == 202, rescan.text


@pytest.mark.parametrize("purpose", ["draft", "install"])
async def test_private_archive(client, db, tmp_path, monkeypatch, purpose):
    from app.services import skill_builder_service

    await prepare(db, client, monkeypatch, tmp_path)
    raw = workflow.pack([("SKILL.md", TEXT["content"].encode())])
    post = await client.post(
        ROOT + "/attachment-files", headers=KEY, files={"file": ("memo.skill", raw)}
    )
    assert post.status_code == 201, post.text
    upload_id = post.json()["upload_id"]
    data = {"upload_id": upload_id, "purpose": purpose}
    response = await client.post(ROOT + "/attachment", headers=KEY, json=data)
    assert response.status_code == 202, response.text
    url = ROOT + "/" + response.json()["id"]
    await run_job()
    view = (await client.get(url)).json()
    proof = {k: view[k] for k in ("report_digest", "decision_digest")}
    if purpose == "draft":
        assert (await client.post(url + "/commit", headers=KEY, json=proof)).status_code == 409
        parent = await skill_builder_service.create_session(
            db, context=unit_context(TEST_USER_ID), user_request="new"
        )
        await db.commit()
        proof.update(consent=True, session_id=str(parent.id), version=parent.updated_at.isoformat())
        r = await client.post(url + "/unpack-to-draft", headers=KEY, json=proof)
        assert r.status_code == 201, r.text
        assert UUID(r.json()["draft_id"]) != parent.id and "installation_id" not in r.json()
    else:
        assert (await client.delete(ROOT + "/" + upload_id)).status_code == 204
        assert (await client.post(url + "/commit", headers=KEY, json=proof)).status_code == 409


async def test_ref_candidates_and_exact_blob(monkeypatch):
    async def fake(url):
        if "/commits/" not in url:
            return b'{"private":false, "full_name":"sample/memo", "default_branch":"main"}'
        if url.endswith("/commits/main"):
            return json.dumps({"sha": SHA}).encode()
        raise AppError("source_missing", "missing", 422)

    monkeypatch.setattr(github, "fetch", fake)
    rules = github.policy.Policy(mode="enforce", sources=["github"], repositories=["sample/memo"])
    ref = await github.resolve(
        rules,
        github.GitHub(
            url="https://github.com/sample/memo/blob/main/mySKILL.md/SKILL.md",
            external_consent=True,
        ),
    )
    assert ref == {"commit": SHA, "prefix": "mySKILL.md", "repo": "sample/memo"}


async def test_pinned_redirects(monkeypatch, db):
    monkeypatch.setattr(github.github_budget, "engine", db.bind)
    from contextlib import asynccontextmanager

    import httpx

    start = f"https://codeload.github.com/sample/memo/zip/{SHA}"
    archive = f"https://github.com/sample/memo/archive/{SHA}.zip"
    seen = []
    redirects = []

    class Data(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"test"

    def respond(req):
        seen.append(str(req.url))
        if redirects:
            return httpx.Response(302, headers={"Location": redirects.pop(0)})
        return httpx.Response(200, stream=Data())

    @asynccontextmanager
    async def client(**kwargs):
        assert kwargs["ssrf_guard"] and kwargs["https_only"] and not kwargs["follow_redirects"]
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as stub:
            yield stub

    monkeypatch.setattr(github, "outbound_http_client", client)
    for url in (
        archive.replace("sample", "other"),
        archive.replace("https", "http"),
        archive.replace(SHA, "b" * 40),
        archive + "?foo",
        archive.replace("github.com", "github.com.invalid"),
    ):
        redirects.append(url)
        with pytest.raises(AppError):
            await github.fetch(start)
        assert seen == [start]
        seen.clear()

    redirects.extend([archive, start, archive, start])
    with pytest.raises(AppError):
        await github.fetch(start)
    assert seen == [start, archive, start, archive]
    redirects.extend([archive, start, archive])
    assert await github.fetch(start) == b"test"


@pytest.mark.parametrize("cancel", [False, True])
async def test_staged_attachment_outlives_upload_gc_but_not_deletion(
    client, db, tmp_path, monkeypatch, cancel
):
    from app.models.skill_intake import SkillIntake

    await prepare(db, client, monkeypatch, tmp_path)
    raw = workflow.pack([("SKILL.md", TEXT["content"].encode())])
    response = await client.post(
        ROOT + "/attachment-files", headers=KEY, files={"file": ("memo.skill", raw)}
    )
    upload_id = response.json()["upload_id"]
    data = {"upload_id": upload_id}
    intake = await client.post(ROOT + "/attachment", headers=KEY, json=data)
    url = ROOT + "/" + intake.json()["id"]
    await run_job()
    view = (await client.get(url)).json()
    proof = {k: view[k] for k in ("report_digest", "decision_digest")}
    if cancel:
        assert (await client.delete(ROOT + "/" + upload_id)).status_code == 204
    upload = await db.get(SkillIntake, UUID(upload_id))
    upload.expires_at = workflow.now()
    await db.commit()
    await workflow.purge(db)
    assert not workflow.stage(upload).parent.exists()
    assert (await client.post(ROOT + "/attachment", headers=KEY, json=data)).status_code == 409
    result = await client.post(url + "/commit", headers=KEY, json=proof)
    assert result.status_code == (409 if cancel else 201), result.text


async def test_last_permitted_github_response(monkeypatch, db):
    monkeypatch.setattr(github.github_budget, "engine", db.bind)
    from contextlib import asynccontextmanager

    import httpx

    class Data(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"last"

    def respond(req):
        return httpx.Response(200, headers={"x-ratelimit-remaining": "0"}, stream=Data())

    @asynccontextmanager
    async def client(**kwargs):
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as stub:
            yield stub

    monkeypatch.setattr(github, "outbound_http_client", client)
    assert await github.fetch("https://api.github.com/repos/sample/memo") == b"last"
    with pytest.raises(AppError) as limited:
        await github.fetch("https://api.github.com/repos/sample/memo")
    assert limited.value.status == 429


@pytest.mark.parametrize(
    "content", [b"not-json", b"[]", b'{"private":false,"full_name":"sample/memo"}']
)
async def test_github_metadata_failure_is_recoverable(monkeypatch, content):
    async def fake(url):
        return content

    monkeypatch.setattr(github, "fetch", fake)
    rules = github.policy.Policy(mode="enforce", sources=["github"], repositories=["sample/memo"])
    with pytest.raises(AppError) as error:
        await github.resolve(
            rules, github.GitHub(url="https://github.com/sample/memo", external_consent=True)
        )
    assert error.value.status == 502 and error.value.code == "source_unavailable"


async def test_missing_selected_commit_returns_conflict(client, db, tmp_path, monkeypatch):
    await prepare(db, client, monkeypatch, tmp_path)
    cache_lost = False

    async def fake(url, *args):
        if url.endswith("/memo"):
            return b'{"private":false,"full_name":"sample/memo","default_branch":"main"}'
        if url.endswith("/commits/main"):
            return json.dumps({"sha": SHA}).encode()
        assert url.endswith(SHA)
        if cache_lost:
            raise AppError("source_missing", "missing", 404)
        return workflow.pack([(f"root/{n}/SKILL.md", TEXT["content"].encode()) for n in ("a", "b")])

    monkeypatch.setattr(github, "fetch", fake)
    data = {"url": "https://github.com/sample/memo", "external_consent": True}
    start = (await client.post(ROOT + "/github", headers=KEY, json=data)).json()
    assert start["state"] == "selecting"
    next(tmp_path.rglob("source.zip")).unlink()
    cache_lost = True
    url = ROOT + "/" + start["id"]
    response = await client.post(url + "/select", headers=KEY, json={"commit": SHA, "path": "a"})
    assert response.status_code == 409
    assert (await client.get(url)).json()["state"] == "selecting"
