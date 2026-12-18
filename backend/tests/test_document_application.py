import io
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from app.services.artifacts import docx_revision
from tests.artifact_test_helpers import assert_application

BACKEND = Path(__file__).resolve().parents[1]
MODULES = BACKEND / "skill-node/node_modules"


@pytest.mark.skipif(
    not shutil.which("node") or not (MODULES / "docx").exists(), reason="Requires skill runtime"
)
@pytest.mark.parametrize("slug", ["docx-document", "xlsx-spreadsheet", "pptx-presentation"])
def test_bundled_office_skills_write_application(tmp_path, slug):
    ext = slug.split("-")[0]
    output = tmp_path / f"output.{ext}"
    node = shutil.which("node")
    assert node
    subprocess.run(
        [
            node,
            f"scripts/create_{ext}.cjs",
            "--input",
            f"examples/e2e-{ext}.json",
            "--output",
            output.name,
        ],
        cwd=BACKEND / "app/seed/system_skill_packages" / slug,
        env={"NODE_PATH": str(MODULES), "OUTPUTS_DIR": str(tmp_path), "PATH": os.environ["PATH"]},
        check=True,
    )
    data = output.read_bytes()
    assert_application(data)
    if ext == "docx":
        result, _ = docx_revision.edit_docx(data, [("/title", None, "새 제목")])
        assert_application(result)

        old = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(old, "w") as dst:
            for name in src.namelist():
                value = src.read(name)
                if name == "docProps/app.xml":
                    value = value.replace(
                        "><Application>몰디</Application></Properties>".encode(), b"/>"
                    )
                dst.writestr(name, value)
        changed, _ = docx_revision.edit_docx(old.getvalue(), [("/title", None, "예전 문서 수정")])
        assert docx_revision.read_spec(changed)[1]["/title"] == "예전 문서 수정"
        with zipfile.ZipFile(io.BytesIO(changed)) as dst, zipfile.ZipFile(old) as src:
            assert dst.read("docProps/app.xml") == src.read("docProps/app.xml")


def test_docx_revision_rejects_changed_generator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import HTTPException

    generator = tmp_path / "create_docx.cjs"
    generator.write_bytes(docx_revision.GENERATOR.read_bytes() + b"\n")
    monkeypatch.setattr(docx_revision, "GENERATOR", generator)
    with pytest.raises(HTTPException) as blocked:
        docx_revision.generate({})
    assert blocked.value.status_code == 409
    assert blocked.value.detail == "DOCX_GENERATOR_CHANGED"
