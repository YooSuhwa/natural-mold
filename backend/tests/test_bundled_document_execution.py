from pathlib import Path

import pytest

from app.agent_runtime.e2e_scripted_model import (
    LANGGRAPH_V3_ARTIFACT_COMMAND,
    SCRIPTED_DOCUMENT_COMMANDS,
    _report_args,
)
from app.marketplace.skill_execution_profiles import manifest
from app.services.execution_contract.identity import ContractError
from app.skills.execution.execution_plans import parse
from app.skills.execution.skill_adapters import bundled_documents


@pytest.mark.parametrize(
    ("marker", "suffix"),
    [
        ("E2E_MARKDOWN_FILE", ".md"),
        ("E2E_DOCX", ".docx"),
        ("E2E_PPTX", ".pptx"),
        ("E2E_XLSX", ".xlsx"),
        ("E2E_HWPX", ".hwpx"),
    ],
)
async def test_only_matching_distribution_can_run(marker: str, suffix: str) -> None:
    item = SCRIPTED_DOCUMENT_COMMANDS[marker]
    slug = Path(item["skill_directory"]).name
    tree = manifest(Path("app/seed/system_skill_packages") / slug)
    cmd = await bundled_documents.resolve(slug, item["command"], tree)
    assert cmd
    assert bundled_documents.outputs(cmd) == (cmd[5],)
    assert cmd[5].endswith(suffix)
    for path in (cmd[1], cmd[3], "new-file"):
        with pytest.raises(ContractError, match="tree_changed"):
            await bundled_documents.resolve(slug, item["command"], {**tree, path: b"modified"})
    assert not await bundled_documents.resolve("community-document", item["command"], tree)


async def test_approved_report_outputs_are_bound_to_command() -> None:
    slug = "docx-document"
    tree = manifest(Path("app/seed/system_skill_packages") / slug)
    command = LANGGRAPH_V3_ARTIFACT_COMMAND["command"]
    cmd = await bundled_documents.resolve(slug, command, tree)
    assert cmd
    assert bundled_documents.outputs(cmd) == (
        "moldy-langgraph-v3-report.md",
        "moldy-langgraph-v3-notes.txt",
    )
    assert await bundled_documents.resolve(slug, command + " --prefix other", tree) is None
    with pytest.raises(ContractError, match="command_invalid"):
        parse(command)
    for locale in ("ko", "en"):
        assert await bundled_documents.resolve(slug, _report_args(locale)["command"], tree)


@pytest.mark.parametrize(
    "value", ["../a.docx", "a.pdf", ".hidden.docx", "a.docx --extra", "a;z.docx"]
)
async def test_invalid_output_stops_before_execution(value: str) -> None:
    slug = "docx-document"
    tree = manifest(Path("app/seed/system_skill_packages") / slug)
    with pytest.raises(ContractError, match="command_invalid"):
        await bundled_documents.resolve(slug, _report_args("ko", value)["command"], tree)


@pytest.mark.parametrize("marker", ["E2E_DOCX", "E2E_XLSX", "E2E_PPTX"])
async def test_private_work_input_is_pinned_without_saving_content(marker, tmp_path):
    from app.skills.execution.execution_plans import command_tokens

    item = SCRIPTED_DOCUMENT_COMMANDS[marker]
    slug = Path(item["skill_directory"]).name
    tree = manifest(Path("app/seed/system_skill_packages") / slug)
    original = command_tokens(item["command"])
    command = item["command"].replace(original[3], '"$OUTPUTS_DIR/.moldy-work/자료.json"')
    cmd = await bundled_documents.resolve(slug, command, tree)
    assert cmd
    work = tmp_path / ".moldy-work"
    work.mkdir()
    source = work / "자료.json"
    with pytest.raises(ContractError, match="input_missing"):
        await bundled_documents.bind_input(cmd, tmp_path)
    source.write_text('{"title":"내부 시험"}')
    one = await bundled_documents.bind_input(cmd, tmp_path)
    assert one and "내부 시험" not in str(one)
    assert await bundled_documents.bind_input(original, tmp_path) is None
    source.write_text('{"title":"다른 자료"}')
    assert await bundled_documents.bind_input(cmd, tmp_path) != one
    for value in ("not json", "[]", "{}"):
        source.write_text(value)
        with pytest.raises(ContractError):
            await bundled_documents.bind_input(cmd, tmp_path)
    source.unlink()
    source.symlink_to(tmp_path / "other.json")
    (tmp_path / "other.json").write_text('{"title":"다른 입력"}')
    with pytest.raises(ContractError):
        await bundled_documents.bind_input(cmd, tmp_path)
    for path in ("../../다른.json", "../다른.json", "nested/다른.json", "자료.txt"):
        with pytest.raises(ContractError):
            await bundled_documents.resolve(slug, command.replace("자료.json", path), tree)


def test_generated_sheets_match_approved_scalar_cells_only():
    from io import BytesIO
    from zipfile import ZipFile

    from app.skills.execution.skill_adapters.bundled_workbook import verify

    raw = (
        b'{"sheets":[{"name":"A","headers":["cost"],"rows":[[100]]},'
        b'{"name":"B","headers":["cost"],"rows":[[200]]}]}'
    )

    def package(value):
        stream = BytesIO()
        with ZipFile(stream, "w") as z:
            z.writestr("[Content_Types].xml", "<Types/>")
            z.writestr(
                "xl/workbook.xml",
                '<workbook><sheets><sheet name="A"/><sheet name="B"/></sheets></workbook>',
            )
            for number, cell in enumerate(("<v>100</v>", value), 1):
                z.writestr(
                    f"xl/worksheets/sheet{number}.xml",
                    '<worksheet><sheetData><row><c r="A1" t="str"><v>cost</v></c></row>'
                    f'<row><c r="A2">{cell}</c></row></sheetData></worksheet>',
                )
        return stream.getvalue()

    verify(package("<v>200</v>"), raw)
    for wrong in ["<v>100</v>", "<f>100+100</f><v>200</v>", "<v>200</v><v>200</v>"]:
        with pytest.raises(ContractError, match="invalid_output"):
            verify(package(wrong), raw)


async def test_replaced_private_document_never_enters_the_runner(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from app.skills.execution.execution_plans import Target

    slug = "docx-document"
    tree = manifest(Path("app/seed/system_skill_packages") / slug)
    cmd = await bundled_documents.resolve(
        slug,
        "node scripts/create_docx.cjs --input "
        '"$OUTPUTS_DIR/.moldy-work/자료.json" --output 자료.docx',
        tree,
    )
    assert cmd
    work = tmp_path / ".moldy-work"
    work.mkdir()
    source = work / "자료.json"
    source.write_text('{"title":"첫 판본"}')
    key = await bundled_documents.bind_input(cmd, tmp_path)
    source.write_text('{"title":"다른 판본"}')
    runner = AsyncMock()
    monkeypatch.setattr(bundled_documents.isolated, "container", runner)
    with pytest.raises(ContractError, match="version_conflict"):
        await bundled_documents.run(
            Target({"working_input": key}, False, files=tree, argv=cmd),
            tmp_path,
            directory=tmp_path,
        )
    runner.assert_not_awaited()
    assert not (tmp_path / "자료.docx").exists()
