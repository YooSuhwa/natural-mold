import json
import os
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from tests.artifact_test_helpers import assert_application

SKILL = Path(__file__).resolve().parents[1] / "app/seed/system_skill_packages/patent-hwpx-generator"


def inventors(count):
    return [
        {"kor": f"발명자{i}", "eng": f"Name & {i}", "dept": f"연구<{i}>", "role": f"직책{i}"}
        for i in range(count)
    ]


def generate(tmp_path, people):
    data = json.loads((SKILL / "examples/e2e-patent.json").read_text())
    data.update(title="검증 & 보존", inventors=people, abstract="새 요약")
    src = tmp_path / "test.json"
    src.write_text(json.dumps(data))
    return subprocess.run(
        [
            sys.executable,
            str(SKILL / "scripts/generate_hwpx.py"),
            "--input",
            str(src),
            "--output",
            "test.hwpx",
        ],
        env={**os.environ, "OUTPUTS_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("count", [1, 3, 5])
def test_form_preserves_only_supplied_fields(tmp_path, count):
    people = inventors(count)
    if count == 5:
        for person, share in zip(people, [0, 10, 15, 25, 50], strict=True):
            person["share"] = f"{share}%"
    result = generate(tmp_path, people)
    assert result.returncode == 0, result.stderr
    assert_application((tmp_path / "test.hwpx").read_bytes())
    with ZipFile(tmp_path / "test.hwpx") as archive:
        assert archive.testzip() is None
        root = ET.fromstring(archive.read("Contents/section0.xml"))  # noqa: S314 - bundled template or its own serialized output
    table = root.find(".//{*}tbl")
    assert table is not None
    rows = table.findall("{*}tr")
    assert int(table.attrib["rowCnt"]) == len(rows) == 1 + count * 3
    span = rows[1].find(".//{*}cellSpan")
    assert span is not None
    assert span.get("rowSpan") == str(count * 3)
    for i, person in enumerate(people):
        name, _, job = rows[1 + 3 * i : 4 + 3 * i]
        assert "".join(name[-3].itertext()) == f"(한글) {person['kor']}(영문) {person['eng']}"
        assert "".join(name[-1].itertext()) == person.get("share", "")
        assert "".join(job[-3].itertext()) == person["dept"]
        assert "".join(job[-1].itertext()) == person["role"]
    content = "".join(root.itertext())
    assert content.count("검증 & 보존") == 2 and "새 요약" in content
    assert not any(s in content for s in ("김 민 준", "20%", "팀원", "팀장", "Viewer 검증 모듈"))


@pytest.mark.parametrize(
    "people",
    [
        [],
        inventors(6),
        [None],
        [{"kor": "이름만"}],
        [{**inventors(1)[0], "share": "120%"}],
        [{**p, "share": "60%"} for p in inventors(2)],
    ],
)
def test_incomplete_or_unsupported_form_never_replaces_valid_file(tmp_path, people):
    output = tmp_path / "test.hwpx"
    output.write_bytes(b"previous")
    result = generate(tmp_path, people)
    assert result.returncode != 0 and "발명자" in result.stderr
    assert output.read_bytes() == b"previous"
