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
