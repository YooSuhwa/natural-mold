"""verify-moldy only. Substitute inspection, paid endpoint and the model's next call."""

import asyncio
import io
import json
import os
import runpy
import sys
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from PIL import Image

from app.agent_runtime import skill_images as images
from app.agent_runtime.e2e_scripted_model import TOKEN_USAGE_METADATA, E2EScriptedChatModel
from app.config import settings
from app.database import async_session
from app.marketplace import skill_execution_profiles as intake
from app.models.agent import Agent
from app.models.credential import Credential
from app.models.skill import AgentSkillLink, Skill
from app.services.execution_contract.identity import digest
from tests.execution_contract.skill_packages import attach
from tests.test_skill_plan_contract import PHOTO, image_command, sequence


def root():
    path = Path(os.environ["MOLDY_TEST_RUN_ROOT"]).resolve(strict=True)
    if (
        path.name != ".moldy-test-run.verify"
        or path.parents[2].name != ".verify-moldy"
        or not settings.database_url.endswith("/moldy_abcd_b")
        or "@127.0.0.1:" not in settings.database_url
        or not settings.e2e_scripted_model_enabled
        or settings.app_env != "dev"
        or not Path(settings.data_root).resolve().is_relative_to(path)
    ):
        raise RuntimeError("Only allowed inside verify-moldy")
    return path


class Pictures:
    name = "fixture"
    base_url = "https://fixture.invalid/v1"
    model = "gpt-image-2"
    account = "demo"
    maximum = Decimal(".04")
    rate = "1"
    engine = settings.document_studio_image

    def __init__(self, record):
        self.binding = (UUID(record["credential"]), record["revision"])
        self.until = datetime.fromisoformat(record["until"])

    def accepts(self, request):
        return request["model"] == self.model and request["prompt"] in PHOTO

    async def send(self, key, request, files):
        assert not files and self.accepts(request)
        with (root() / ("attempts-" + digest(key))).open("ab") as attempts:
            attempts.write(b"1")
        with (root() / ("sent-" + digest(key))).open("x") as f:
            f.write(str(PHOTO.index(request["prompt"])))
        if (root() / "lose-receipt").exists():
            raise TimeoutError
        return await self.lookup(key)

    async def lookup(self, key):
        path = root() / ("sent-" + digest(key))
        if not path.exists():
            return None
        data = io.BytesIO()
        Image.new("RGB", (960, 540), (100 * int(path.read_text()), 140, 60)).save(data, "PNG")
        return images.Receipt(
            digest(key), Decimal(".034"), datetime.now(UTC).date(), data.getvalue()
        )


def record():
    return json.loads((root() / "replay.json").read_text())


def service(_):
    return Pictures(record()) if (root() / "replay.json").exists() else None


async def inspect(db, fence, agent_id, skill):
    data = record()
    row = data["skills"].get(str(skill.id))
    if not row:
        return None
    return intake.Inspection(
        UUID(row["installation"]),
        UUID(row["revision"]),
        UUID(row["inspection"]),
        "1",
        row["sha"],
        "a" * 64,
        row["profile"],
        "c" * 64,
        "d" * 64,
        "allowed",
        datetime.fromisoformat(data["until"]),
        (Pictures(data).binding,) if row["image"] else (),
    )


async def seed(agent_id):
    async with async_session() as db:
        agent = await db.get_one(Agent, UUID(agent_id))
        if (root() / "replay.json").exists():
            for skill_id in record()["skills"]:
                db.add(AgentSkillLink(agent_id=agent.id, skill_id=UUID(skill_id)))
            await db.commit()
            return
        cred = Credential(
            tenant_id=agent.tenant_id,
            org_id=agent.org_id,
            user_id=agent.user_id,
            definition_key="test",
            name="fixture",
            data_encrypted="stub",
            key_id="fixture",
        )
        db.add(cred)
        await db.flush()
        data = {
            "credential": str(cred.id),
            "revision": cred.connection_revision,
            "until": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
            "skills": {},
        }
        directory = Path(settings.data_root) / "replay"
        directory.mkdir(parents=True, exist_ok=True)
        ctx = SimpleNamespace(runtime_root=directory, descriptors={})
        run = SimpleNamespace(
            agent_id=agent.id, user_id=agent.user_id, org_id=agent.org_id, tenant_id=agent.tenant_id
        )
        verdicts = {}
        for slug, kind in [
            ("xlsx-studio", "studio"),
            ("hwpx-studio", "studio"),
            ("pptx-studio", "studio"),
            ("diagram-design", "diagram"),
            ("image-generation", "image"),
        ]:
            await attach(
                db,
                run,
                ctx,
                Pictures(data),
                verdicts,
                slug,
                kind,
                settings.document_diagram_image if kind == "diagram" else Pictures.engine,
            )
            skill = await db.get_one(Skill, ctx.descriptors[slug].id)
            skill.storage_path = "replay/" + slug
            v = verdicts[skill.id]
            data["skills"][str(skill.id)] = {
                "installation": str(v.installation_id),
                "revision": str(v.skill_revision_id),
                "inspection": str(v.inspection_id),
                "sha": v.execution_tree_hash,
                "profile": v.profile_digest,
                "image": kind == "image",
            }
        await db.commit()
        (root() / "replay.json").write_text(json.dumps(data))


def script(cid, mode):
    def prepared_pair():
        return (
            "prepare_image_batch",
            {
                "items": [
                    {
                        "model": Pictures.model,
                        "prompt": p,
                        "aspect_ratio": "16:9",
                        "image_size": "1K",
                        "references": [],
                    }
                    for p in PHOTO
                ]
            },
            0,
        )

    stream = sequence(cid)
    reply = None
    while True:
        try:
            name, args, n = stream.send(reply)
        except StopIteration:
            break
        if args.get("kind") == "diagram":
            args["code"] = args["code"].replace(
                'aria-label="접수 후 확인하고 완료">',
                'aria-labelledby="flow-title flow-desc"><title id="flow-title">운영 절차</title>'
                '<desc id="flow-desc">접수 후 확인하고 완료</desc>',
            )
        if (
            n == 3
            and mode in ("docs", "manual", "legacy", "compare")
            or n == 5
            and mode in ("double", "restart", "lost")
        ):
            break
        if n == 3 and mode in (
            "0",
            "1",
            "lost",
            "reject",
            "cancel",
            "restart",
            "double",
            "unknown",
        ):
            yield prepared_pair()
        reply = yield name, args, n


original = E2EScriptedChatModel._generate


def generate(self, messages, *args, **kwargs):
    text = self._latest_human_text(messages)
    if not text.startswith("스킬 재생 "):
        return original(self, messages, *args, **kwargs)
    _, _, mode, cid = text.split()
    stream = script(UUID(cid), mode)
    results = [m for m in messages if isinstance(m, ToolMessage)]

    def answer(content="", calls=None):
        return ChatResult(
            generations=[
                ChatGeneration(
                    message=AIMessage(
                        content=content,
                        tool_calls=calls or [],
                        usage_metadata=TOKEN_USAGE_METADATA.copy(),
                    )
                )
            ]
        )

    if mode == "parallel":
        if results:
            return answer("스킬 재생 완료")
        return answer(
            calls=[
                {
                    "name": "execute_in_skill",
                    "id": "call_" + uuid4().hex,
                    "args": {
                        "skill_directory": f"/runtime/{UUID(cid)}/skills/image-generation/",
                        "command": image_command(prompt),
                    },
                    "type": "tool_call",
                }
                for prompt in PHOTO
            ]
        )

    try:
        name, inputs, n = next(stream)
        for msg in results:
            raw = msg.content
            if msg.status == "error" or msg.name != name or not isinstance(raw, str):
                print("Replay stopped", name, msg.name, msg.status, flush=True)
                return answer("스킬 재생 중단")
            if name == "export_saved_pdf":
                value = {"file": str(inputs["filename"]).split(".")[0] + ".pdf"}
                assert value["file"] in raw
            elif raw.startswith("OUTPUT_FILES:"):
                value = {"file": raw.split(": ", 1)[1]}
            else:
                value = json.loads(raw.split("\n\nOUTPUT_FILES:")[0])
            name, inputs, n = stream.send(value)
    except StopIteration:
        return answer("스킬 재생 완료")
    if name not in self._bound_tool_names:
        print("Unavailable", name, self._bound_tool_names, flush=True)
        return answer("스킬 도구 없음")
    if mode == "0" and n == 3 and results and results[-1].name == "prepare_image_batch":
        time.sleep(8)
    print("Replay step", mode, len(results), name, n, flush=True)
    return answer(
        calls=[{"name": name, "id": "call_" + uuid4().hex, "args": inputs, "type": "tool_call"}]
    )


if __name__ == "__main__":
    root()
    intake.read_inspection = inspect
    images.provider_for = service
    E2EScriptedChatModel._generate = generate
    if sys.argv[1] == "seed":
        asyncio.run(seed(sys.argv[2]))
    elif sys.argv[1] == "-m":
        sys.argv = sys.argv[2:]
        runpy.run_module(sys.argv[0], run_name="__main__", alter_sys=True)
