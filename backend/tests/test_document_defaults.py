import os

import pytest

from app.config import _settings_from_env_file

FEATURES = (
    "document_read_v2",
    "document_range_tools",
    "artifact_revisions",
    "document_editor_enabled",
    "document_slide_charts_enabled",
    "document_sheet_charts_enabled",
    "document_word_import_enabled",
    "document_hangul_import_enabled",
    "document_hangul_pdf_enabled",
    "document_ocr_enabled",
)


@pytest.mark.parametrize("disabled", [False, True])
def test_installed_defaults_and_explicit_off(monkeypatch, disabled):
    for key in list(os.environ):
        if key.startswith("DOCUMENT_") or key == "ARTIFACT_REVISIONS":
            monkeypatch.delenv(key)
    monkeypatch.setenv("APP_ENV", "production")
    bare = _settings_from_env_file(None)
    assert bare.document_read_v2 and bare.document_range_tools and bare.artifact_revisions
    assert not bare.document_editor_enabled
    assert not bare.document_hangul_import_enabled
    monkeypatch.setenv("DOCUMENT_EDITOR_BUILD", "on")
    for name in ("ENGINE", "HANGUL", "PRINT"):
        monkeypatch.setenv(f"DOCUMENT_{name}_IMAGE", "sha256:" + "d" * 64)
    if disabled:
        for feature in FEATURES:
            monkeypatch.setenv(feature.upper(), "false")
    installed = _settings_from_env_file(None)
    for feature in FEATURES:
        assert getattr(installed, feature) is not disabled, feature


def test_local_editor_hash_and_emergency_stop(tmp_path, monkeypatch):
    import hashlib
    import json

    from app.config import _local_text_editor

    build = "text-0.14.625-1"
    manifest = tmp_path / "src/lib/api/text-engine.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"build": build, "script": hashlib.sha256(b"ok").hexdigest()}))
    script = tmp_path / "public/document-engines" / build / "text.js"
    assert not _local_text_editor(tmp_path)
    script.parent.mkdir(parents=True)
    script.write_bytes(b"ok")
    assert _local_text_editor(tmp_path)
    script.write_bytes(b"bad")
    assert not _local_text_editor(tmp_path)
    monkeypatch.setenv("DOCUMENT_EDITOR_BUILD", "off")
    monkeypatch.setenv("DOCUMENT_EDITOR_ENABLED", "true")
    assert not _settings_from_env_file(None).document_editor_enabled


@pytest.mark.asyncio
async def test_missing_reader_image_does_not_advertise_ocr_or_uploads(client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "document_worker_socket", "")
    monkeypatch.setattr(settings, "document_worker_image", "moldy-reader:unavailable")
    monkeypatch.setattr(settings, "document_ocr_enabled", True)
    monkeypatch.setattr(settings, "document_editor_enabled", False)
    monkeypatch.setattr("app.services.document_jobs.local_image_available", lambda _: False)
    result = (await client.get("/api/documents/capabilities")).json()
    assert result["read_v2"] and result["range_tools"] and result["revisions"]
    assert not result["formats"] and not result["ocr"]
    assert "editors" not in result and "generation" not in result


def test_local_skill_engines_without_bundle(monkeypatch):
    for key in list(os.environ):
        if key.startswith(("DOCUMENT_", "SKILL_SANDBOX_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("APP_ENV", "dev")
    pin = "sha256:" + "a" * 64
    monkeypatch.setenv("DOCUMENT_ENGINE_IMAGE", "unverified:latest")
    bare = _settings_from_env_file(None)
    assert not bare.document_sheet_charts_enabled
    assert not bare.planned_sandbox_enabled
    monkeypatch.setenv("DOCUMENT_ENGINE_IMAGE", pin)
    monkeypatch.setenv("SKILL_SANDBOX_IMAGE", pin)
    local = _settings_from_env_file(None)
    assert local.document_editor_enabled
    assert local.document_slide_charts_enabled and local.document_sheet_charts_enabled
    assert not local.document_hangul_pdf_enabled
    assert local.planned_sandbox_enabled and not local.skill_sandbox_enabled
    monkeypatch.setenv("DOCUMENT_HANGUL_IMAGE", pin)
    monkeypatch.setenv("DOCUMENT_SHEET_CHARTS_ENABLED", "false")
    monkeypatch.setenv("SKILL_SANDBOX_ENABLED", "false")
    limited = _settings_from_env_file(None)
    assert limited.document_hangul_pdf_enabled and limited.document_slide_charts_enabled
    assert not limited.document_sheet_charts_enabled
    assert not limited.planned_sandbox_enabled
    monkeypatch.setenv("DOCUMENT_EDITOR_BUILD", "off")
    assert not _settings_from_env_file(None).document_editor_enabled
