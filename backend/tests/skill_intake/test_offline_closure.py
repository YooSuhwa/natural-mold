"""Repeatable D acceptance checks without remote GitHub or model traffic."""

import hashlib
import json
import os
from contextlib import asynccontextmanager
from datetime import timedelta

import httpx
import pytest

from app.config import settings
from app.exceptions import AppError
from app.skills.intake import github, osv, scanner, workflow
from tests.skill_intake.test_workflow import TEXT


async def test_github_retry_after_is_shared_before_next_call(monkeypatch, db):
    monkeypatch.setattr(github.github_budget, "engine", db.bind)
    seen = []

    @asynccontextmanager
    async def stub(**kwargs):
        def response(request):
            seen.append(request.url.path)
            return httpx.Response(403, headers={"Retry-After": "42"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            yield client

    monkeypatch.setattr(github, "outbound_http_client", stub)
    for n in range(2):
        with pytest.raises(AppError) as err:
            await github.fetch(f"https://api.github.com/repos/user/demo{n}")
        assert err.value.status == 429
        assert err.value.details and 1 <= int(str(err.value.details["retry_after"])) <= 42
    assert seen == ["/repos/user/demo0"]


def _bundle(root, *, valid=True):
    hashes = {}
    for name in osv.ECOSYSTEMS:
        row = {
            "id": "TEST-2026-001",
            "summary": "Offline marker",
            "affected": [
                {"package": {"name": "local-demo", "ecosystem": name}, "versions": ["1.0.0"]}
            ],
        }
        entries = [("marker.json", json.dumps(row).encode())]
        if not valid:
            entries.append(("bad.json", b'{"id":123,"affected":[]}'))
        raw = workflow.pack(entries)
        (root / name).mkdir(exist_ok=True)
        (root / name / "all.zip").write_bytes(raw)
        hashes[name] = hashlib.sha256(raw).hexdigest()
    return hashes


def test_invalid_record_does_not_replace_the_working_bundle(tmp_path):
    store = tmp_path / "store"
    good = osv.activate(tmp_path, store, workflow.now(), _bundle(tmp_path))
    with pytest.raises(ValueError, match="invalid advisory id"):
        osv.activate(tmp_path, store, workflow.now(), _bundle(tmp_path, valid=False))
    assert (store / "current").resolve() == good
    with pytest.raises(ValueError, match="expired"):
        osv.activate(tmp_path, store, workflow.now() - timedelta(days=7), _bundle(tmp_path))
    assert (store / "current").resolve() == good


@pytest.mark.skipif(not os.getenv("D_SCAN_IMAGE"), reason="requires pinned offline inspector")
@pytest.mark.parametrize("ecosystem", osv.ECOSYSTEMS)
async def test_offline_snapshot_reaches_real_cli(tmp_path, monkeypatch, ecosystem):
    store = tmp_path / "store"
    monkeypatch.setattr(settings, "skill_inspector_image", os.environ["D_SCAN_IMAGE"])
    monkeypatch.setattr(settings, "skill_osv_root", str(store / "current"))
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text(TEXT["content"])

    def write_dep(version):
        if ecosystem == "PyPI":
            (pkg / "requirements.txt").write_text(f"local-demo=={version}\n")
        else:
            (pkg / "package.json").write_text(
                json.dumps(
                    {"name": "memo", "version": "0.0.1", "dependencies": {"local-demo": version}}
                )
            )

    write_dep("1.0.0")
    assert "osv_missing" in scanner.local_rules(pkg, {})["missing_checks"]
    osv.activate(tmp_path, store, workflow.now(), _bundle(tmp_path))
    found = await scanner.scan(pkg, {})
    write_dep("2.0.0")
    clean = await scanner.scan(pkg, {})
    assert any(f["rule_id"] == "SC4" for f in found["findings"])
    assert found["complete"] and clean["complete"]
    assert found["score"] > clean["score"]


@pytest.mark.parametrize(
    "mode", ["missing", "stale", "overwrite_existing", "new_copy", "reuse_or_update"]
)
async def test_market_target_and_explicit_strategy(mode, client, db, monkeypatch, tmp_path):
    from uuid import UUID, uuid4

    from app.models.skill import Skill
    from tests.skill_intake.test_workflow import ROOT, run_job, safe, setup
    from tests.test_marketplace_install import _make_published_skill_item

    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(scanner, "scan", safe)
    item, version = await _make_published_skill_item(
        db, storage_path=tmp_path / "marketplace-versions" / "v1"
    )
    await db.commit()

    async def receive(key, strategy, **target):
        return await client.post(
            ROOT + "/marketplace",
            headers={"Idempotency-Key": key},
            json={
                "item_id": str(item.id),
                "version_id": str(version.id),
                "install_mode": strategy,
                **target,
            },
        )

    async def complete(receipt, *, overwrite=False):
        assert receipt.status_code == 202, receipt.text
        url = ROOT + "/" + receipt.json()["id"]
        await run_job()
        view = (await client.get(url)).json()
        proof = {k: view[k] for k in ("decision_digest", "report_digest")}

        async def confirm():
            return await client.post(
                url + "/commit", headers={"Idempotency-Key": "commit"}, json=proof
            )

        if overwrite:
            assert (await confirm()).status_code == 409
            assert "confirm_and_commit" in view["allowed_actions"]
            proof["confirmed"] = True
        result = await confirm()
        assert result.status_code == 201, result.text
        return result.json()

    if mode == "missing":
        assert (await receive("first", "overwrite_existing")).status_code == 409
        return
    first = await complete(await receive("first", "reuse_or_update"))
    previous = await db.get(Skill, UUID(first["skill_id"]))
    old_slug = previous.slug
    if mode == "stale":
        assert (
            await receive("second", "overwrite_existing", installation_id=str(uuid4()))
        ).status_code == 409
        return
    receipt = await receive("second", mode, installation_id=first["marketplace_installation_id"])
    result = await complete(receipt, overwrite=mode == "overwrite_existing")
    assert receipt.json()["source"]["install_mode"] == mode
    assert receipt.json()["source"]["market_version"] == "0.1.0"
    assert (first["skill_id"] == result["skill_id"]) == (mode != "new_copy")
    assert (first["revision_id"] == result["revision_id"]) == (mode == "reuse_or_update")
    if mode == "new_copy":
        copy = await db.get(Skill, UUID(result["skill_id"]))
        assert copy.slug != old_slug


async def test_stale_case_edit_reports_current_visible_successor(client, db, tmp_path, monkeypatch):
    from tests.skill_intake.test_evaluation import _install_for_evaluation

    skill = await _install_for_evaluation(db, client, tmp_path, monkeypatch)
    await db.commit()
    root = f"/api/skills/{skill.id}/evaluations"
    body = {"name": "original", "evals": [{"input": "하나"}]}
    saved = (await client.post(root, json=body)).json()
    original = saved["id"]
    assert saved["latest_visible_id"] == original
    for name in ("second", "third"):
        key = saved["id"]
        response = await client.put(
            f"{root}/{key}", headers={"If-Match": f'"{key}"'}, json={**body, "name": name}
        )
        assert response.status_code == 201
        saved = response.json()
        assert saved["id"] != key
        assert saved["latest_visible_id"] == saved["id"]

    async def latest():
        conflict = await client.delete(f"{root}/{original}", headers={"If-Match": f'"{original}"'})
        assert conflict.status_code == 412
        assert conflict.json()["error"]["code"] == "stale_version"
        latest_id = conflict.json()["error"]["details"]["latest"]
        for missing in (
            await client.delete(f"{root}/{original}"),
            await client.put(f"{root}/{original}", json=body),
        ):
            assert missing.status_code == 428
            assert missing.json()["error"]["code"] == "version_required"
            assert missing.json()["error"]["details"]["latest"] == latest_id
        initial = (await client.get(f"{root}/{original}")).json()
        archived = (await client.get(root, params={"archived": True})).json()
        assert initial["latest_visible_id"] == latest_id
        assert initial == next(row for row in archived if row["id"] == original)
        return latest_id

    assert await latest() == saved["id"]
    assert (await client.get(f"{root}/{original}")).json()["name"] == "original"
    key = saved["id"]
    assert (
        await client.delete(f"{root}/{key}", headers={"If-Match": f'"{key}"'})
    ).status_code == 204
    assert await latest() is None


@pytest.mark.parametrize("metadata", [{"llm_requested": True}, {"inference_usage": {"tokens": 1}}])
def test_model_review_must_not_enter_the_offline_report(metadata):
    doc = {
        "metadata": {"skillspector_version": "2.14.0", "llm_requested": False, **metadata},
        "risk_assessment": {"score": 0, "recommendation": "SAFE"},
        "analysis_completeness": {"execution_successful": True, "is_complete": True},
        "execution_successful": True,
        "issues": [],
    }
    with pytest.raises(ValueError, match="invalid_report"):
        scanner.normalize(json.dumps(doc).encode(), 0, {"l2": [], "missing_checks": []})


async def test_private_attachment_reopens_in_a_distinct_builder(client, db, tmp_path, monkeypatch):
    from uuid import UUID

    from app.services import skill_builder_service
    from app.skills.intake import tools
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID, TestSession
    from tests.skill_intake.test_workflow import KEY, ROOT, run_job, safe, setup

    await setup(db, client, monkeypatch, tmp_path)
    if image := os.getenv("D_SCAN_IMAGE"):
        monkeypatch.setattr(settings, "skill_inspector_image", image)
    else:
        monkeypatch.setattr(scanner, "scan", safe)
    ctx = unit_context(TEST_USER_ID)
    parent = await skill_builder_service.create_session(db, context=ctx, user_request="new")
    await db.commit()
    original = parent.draft_package

    async def authorize(session):
        await skill_builder_service.get_session(session, parent.id, ctx)

    read, writes = tools.build(ctx, TestSession, authorize, builder=parent.id)
    raw = workflow.pack([("SKILL.md", TEXT["content"].encode())])
    file = await client.post(
        ROOT + "/attachment-files", headers=KEY, files={"file": ("memo.skill", raw)}
    )
    data = {"attachment_id": file.json()["upload_id"], "purpose": "draft"}
    pending = await read.ainvoke(data)
    assert pending["state"] == "inspecting"
    assert (await read.ainvoke(data))["id"] == pending["id"]
    await run_job()
    viewed = await read.ainvoke({"intake_id": pending["id"]})
    assert viewed["state"] == "ready" and "unpack-to-draft" in viewed["allowed_actions"]
    proof = {
        "intake_id": pending["id"],
        "decision_digest": viewed["decision_digest"],
        "report_digest": viewed["report_digest"],
    }
    assert "error" in await writes[0].ainvoke({**proof, "operation": "commit"})
    unpack = next(t for t in writes if t.name == "unpack_attachment_to_draft")
    assert "error" in await unpack.ainvoke({**proof, "version": "old"})
    approved = {**proof, "version": parent.updated_at.isoformat()}
    answer = await unpack.ainvoke(approved)
    assert UUID(answer["draft_id"]) != parent.id
    assert await unpack.ainvoke(approved) == answer
    await db.refresh(parent)
    assert parent.draft_package == original
    created = await skill_builder_service.get_session(db, UUID(answer["draft_id"]), ctx)
    assert created and created.draft_package and "메모" in str(created.draft_package)


@pytest.mark.parametrize("embedded", [False, True])
async def test_install_and_reuse_never_generate_cases(embedded, client, db, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from uuid import UUID

    from sqlalchemy import select

    from app.models.skill_evaluation import SkillEvaluationRun
    from app.services import skill_evaluation_set_preparation as preparation
    from tests.skill_intake.test_workflow import ROOT, run_job, safe, setup
    from tests.test_marketplace_install_evaluation_preparation import (
        _latest_evaluation_set,
        _published_skill_item,
    )

    await setup(db, client, monkeypatch, tmp_path)
    if image := os.getenv("D_SCAN_IMAGE"):
        monkeypatch.setattr(settings, "skill_inspector_image", image)
    else:
        monkeypatch.setattr(scanner, "scan", safe)
    blocked = AsyncMock(side_effect=AssertionError("unexpected generation"))
    monkeypatch.setattr(preparation, "generate_skill_smoke_eval_payload", blocked)
    item = await _published_skill_item(db, tmp_path, include_evals=embedded)
    await db.commit()
    requests = []
    for key in ("install", "reuse"):
        headers = {"Idempotency-Key": key}
        source = {"item_id": str(item.id), "version_id": str(item.latest_version_id)}
        received = await client.post(ROOT + "/marketplace", headers=headers, json=source)
        assert received.status_code == 202, received.text
        await run_job()
        url = ROOT + "/" + received.json()["id"]
        view = (await client.get(url)).json()
        proof = {k: view[k] for k in ("report_digest", "decision_digest")}
        result = await client.post(url + "/commit", headers=headers, json=proof)
        assert result.status_code == 201, (view, result.text)
        skill = UUID(result.json()["skill_id"])
        saved = await _latest_evaluation_set(db, skill)
        if embedded:
            assert saved and saved.source_kind == "marketplace_import"
            first = saved.evals[0]
            assert isinstance(first, dict)
            assert first["input"] == "Extract marketplace action items."
        else:
            assert not saved
        requests.append((skill, saved.id if saved else None))
        assert not await db.scalar(select(SkillEvaluationRun))
        blocked.assert_not_called()
    assert requests[0] == requests[1]


@pytest.mark.parametrize("failure", ["checksum", "size", "stale", "sample", None])
async def test_osv_refresh_stages_and_validates_before_switch(tmp_path, monkeypatch, failure):
    import base64
    from email.utils import format_datetime

    from scripts import refresh_skill_osv as updater

    store = tmp_path / "snapshots"
    first = osv.activate(tmp_path, store, workflow.now() - timedelta(days=1), _bundle(tmp_path))
    monkeypatch.setattr(settings, "skill_inspector_image", "sha256:" + "1" * 64)
    monkeypatch.setattr(settings, "skill_osv_root", str(store / "current"))
    seen = []
    samples = []

    def respond(request):
        name = request.url.path.split("/")[1]
        assert (
            str(request.url) == f"https://osv-vulnerabilities.storage.googleapis.com/{name}/all.zip"
        )
        seen.append(name)
        raw = (tmp_path / name / "all.zip").read_bytes()
        md5 = base64.b64encode(hashlib.md5(raw, usedforsecurity=False).digest()).decode()
        stamp = workflow.now() - timedelta(days=8 if failure == "stale" else 0)
        return httpx.Response(
            200,
            headers={
                "content-length": str(len(raw) - int(failure == "size")),
                "last-modified": format_datetime(stamp),
                "x-goog-hash": "crc32c=stub, md5=" + ("wrong" if failure == "checksum" else md5),
            },
            stream=httpx.ByteStream(raw),
        )

    def client(**opts):
        assert opts["https_only"] and opts["ssrf_guard"]
        assert not opts["follow_redirects"] and not opts["environment_proxies"]
        return httpx.AsyncClient(transport=httpx.MockTransport(respond))

    async def scan(pkg, profile):
        assert (store / "current").resolve() == first
        assert settings.skill_osv_root != str(store / "current")
        assert scanner.osv_version() not in {"missing", "expired"}
        samples.append(pkg.name)
        return {
            "complete": True,
            "findings": [] if failure == "sample" and len(samples) == 2 else [{"rule_id": "SC4"}],
        }

    monkeypatch.setattr(updater, "outbound_http_client", client)
    monkeypatch.setattr(scanner, "scan", scan)
    if failure:
        with pytest.raises(
            ValueError,
            match={
                "checksum": "checksum",
                "size": "declared size",
                "stale": "expired",
                "sample": "sample did not match",
            }[failure],
        ):
            await updater.refresh(store)
        assert (store / "current").resolve() == first
    else:
        fresh = await updater.refresh(store)
        assert (store / "current").resolve() == fresh != first
        assert seen == ["PyPI", "npm"] and samples == ["sample-PyPI", "sample-npm"]
    assert settings.skill_osv_root == str(store / "current")
    assert first.is_dir()
