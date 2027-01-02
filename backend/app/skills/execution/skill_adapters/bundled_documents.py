"""Run only the shipped generators and their immutable inputs in the pinned container."""

import asyncio
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from app.agent_runtime.personal_sandbox_document import BUNDLED_DOCUMENT_HASHES, read_input
from app.agent_runtime.sandbox_contract import SkillSandboxError
from app.marketplace.skill_execution_profiles import manifest
from app.services.execution_contract.identity import ContractError
from app.skills.execution.execution_plans import Target, command_tokens, fingerprint, require
from app.skills.package_hash import digest_package_files

from . import bundled_workbook, isolated

_GENERATORS = {
    "markdown-document": ("python", "scripts/generate.py", "md"),
    "docx-document": ("node", "scripts/create_docx.cjs", "docx"),
    "xlsx-spreadsheet": ("node", "scripts/create_xlsx.cjs", "xlsx"),
    "pptx-presentation": ("node", "scripts/create_pptx.cjs", "pptx"),
    "patent-hwpx-generator": ("python", "scripts/generate_hwpx.py", "hwpx"),
}
_PACKAGE_ROOT = Path(__file__).resolve().parents[3] / "seed/system_skill_packages"
_REPORT = ("node", "scripts/create_langgraph_v3_artifacts.cjs", "--prefix", "moldy-langgraph-v3")


_WORK = "$OUTPUTS_DIR/.moldy-work/"


def private_name(cmd: tuple[str, ...]) -> str | None:
    if len(cmd) != 6 or not cmd[3].startswith(_WORK):
        return None
    name = cmd[3][len(_WORK) :]
    require(re.fullmatch(r"[\w][\w ()-]{0,100}\.json", name), "command_invalid")
    return name


def private_data(directory: Path, name: str) -> bytes:
    try:
        raw = read_input(directory, name)
        require(len(raw) <= isolated.LIMIT, "command_invalid")
        value = json.loads(raw.decode("utf-8"))
        require(isinstance(value, dict) and value, "command_invalid")
        return raw
    except (SkillSandboxError, ValueError, RecursionError) as exc:
        absent = isinstance(exc.__cause__, FileNotFoundError)
        raise ContractError("input_missing" if absent else "command_invalid") from exc


async def bind_input(cmd: tuple[str, ...], directory: Path) -> str | None:
    name = private_name(cmd)
    if not name:
        return None
    raw = await asyncio.to_thread(private_data, directory, name)
    return fingerprint([name, raw.decode("utf-8")])


async def resolve(slug: str, command: str, tree: dict[str, bytes]) -> tuple[str, ...] | None:
    generator = _GENERATORS.get(slug)
    if not generator or len(command) > 8192:
        return None
    cmd = command_tokens(command)
    if not (slug == "docx-document" and cmd == _REPORT):
        if cmd[:2] != generator[:2]:
            return None
        name = private_name(cmd)
        if name:
            require(
                slug in BUNDLED_DOCUMENT_HASHES
                and await asyncio.to_thread(digest_package_files, sorted(tree.items()))
                == BUNDLED_DOCUMENT_HASHES[slug],
                "tree_changed",
            )
        require(
            len(cmd) == 6
            and cmd[2] == "--input"
            and cmd[4] == "--output"
            and (
                name
                or (re.fullmatch(r"examples/[\w-]+(?:\.[\w-]+)?\.json", cmd[3]) and cmd[3] in tree)
            )
            and re.fullmatch(r"[\w][\w ()-]{0,100}\." + generator[2], cmd[5]),
            "command_invalid",
        )
    require(tree == await asyncio.to_thread(manifest, _PACKAGE_ROOT / slug), "tree_changed")
    return cmd


def outputs(cmd: tuple[str, ...]) -> tuple[str, ...]:
    if cmd == _REPORT:
        return ("moldy-langgraph-v3-report.md", "moldy-langgraph-v3-notes.txt")
    return (cmd[5],)


_LAUNCH = """
import os,stat,subprocess,sys
from pathlib import Path
out=Path('/tmp/out')
out.mkdir()
n=int(sys.argv[1])
names=sys.argv[2:2+n]
env=dict(os.environ, OUTPUTS_DIR=str(out), PYTHONDONTWRITEBYTECODE='1')
args=sys.argv[2+n:]
if len(args)==6 and args[3].startswith('$OUTPUTS_DIR/.moldy-work/'):
    work=out/'.moldy-work'
    work.mkdir()
    path=work/Path(args[3]).name
    path.write_bytes(Path('/job/inputs/data.json').read_bytes())
    args[3]=str(path)
subprocess.run(args, env=env, check=True, stdout=subprocess.DEVNULL)
if {p.name for p in out.iterdir()} - {'.moldy-work'} != set(names):
    sys.exit(1)
for name in names:
    p=out / name
    if not stat.S_ISREG(p.lstat().st_mode):
        sys.exit(1)
    data=p.open('rb').read(1048577)
    sys.stdout.buffer.write(len(data).to_bytes(4,'big') + data)
"""


async def run(target: Target, root: Path, *, directory: Path | None = None) -> str:
    from app.skills.execution.skill_dispatch import recheck

    names = outputs(target.argv)
    with TemporaryDirectory() as folder:
        if not target.files:
            raise ValueError("Missing document generator")
        await asyncio.to_thread(isolated.stage, Path(folder) / "package", target.files)
        raw = b""
        source = private_name(target.argv)
        if source:
            if directory is None:
                raise ContractError("scope_changed")
            raw = await asyncio.to_thread(private_data, directory, source)
            require(
                fingerprint([source, raw.decode("utf-8")]) == target.evidence.get("working_input"),
                "version_conflict",
            )
            await asyncio.to_thread(isolated.stage, Path(folder) / "inputs", {"data.json": raw})
        await asyncio.to_thread(Path(folder).chmod, 0o755)
        await recheck()
        data = await isolated.container(
            target.evidence["runner"][2],
            Path(folder),
            [str(len(names)), *names, *target.argv],
            launcher=_LAUNCH,
        )
    await recheck()
    for name in names:
        size = int.from_bytes(data[:4], "big")
        require(0 < size <= len(data) - 4)
        if source and name.endswith(".xlsx"):
            await asyncio.to_thread(bundled_workbook.verify, data[4 : 4 + size], raw)
        elif source:
            from app.services.artifacts.office_checks import check_office

            try:
                await asyncio.to_thread(check_office, data[4 : 4 + size], Path(name).suffix[1:])
            except ValueError as exc:
                raise ContractError("invalid_output") from exc
        with (root / name).open("xb") as stream:
            stream.write(data[4 : 4 + size])
        data = data[4 + size :]
    require(not data)
    return ", ".join(names)
