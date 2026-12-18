"""verify-moldy only. Substitute inspection, paid endpoint and the model's next call."""

import asyncio
import base64
import io
import json
import os
import runpy
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from PIL import Image
from sqlalchemy import select

from app.agent_runtime.e2e_scripted_model import TOKEN_USAGE_METADATA, E2EScriptedChatModel
from app.agent_runtime.skill_adapters import apimaster
from app.config import settings
from app.credentials.tenant_encryption import seal
from app.database import async_session
from app.marketplace import skill_execution_profiles as intake
from app.models.agent import Agent
from app.models.credential import Credential
from app.models.marketplace import SkillCredentialBinding
from app.models.skill import AgentSkillLink, Skill
from app.outbound.client import outbound_http_client
from app.seed.default_marketplace_skills import IMAGE_SKILL_REQUIREMENTS
from app.services import image_model_wire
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


def wire(request):
    key = request.headers["Idempotency-Key"]
    assert request.headers["Authorization"] == "Bearer fixture-only"
    path = root() / ("sent-" + digest(key))
    ids = {"X-Image-Submission-Id": digest(key), "X-Original-Request-Id": "request-" + key}
    if request.method == "POST":
        if str(request.url) == "https://api.openai.com/v1/images/generations":
            assert json.loads(request.content)["model"] == "gpt-image-2"
            with (root() / ("attempts-" + digest(key))).open("ab") as attempts:
                attempts.write(b"1")
            with path.open("x") as f:
                f.write("0")
            result = io.BytesIO()
            Image.new("RGB", (960, 540), (10, 90, 20)).save(result, "PNG")
            return httpx.Response(
                200, json={"data": [{"b64_json": base64.b64encode(result.getvalue()).decode()}]}
            )
        assert str(request.url) == apimaster.BASE + "/images/generations"
        body = json.loads(request.content)
        assert body == {"model": apimaster.MODEL, "prompt": body["prompt"], "size": "1536x864"}
        with (root() / ("attempts-" + digest(key))).open("ab") as attempts:
            attempts.write(b"1")
        with path.open("x") as f:
            f.write(str(PHOTO.index(body["prompt"])))
        if (root() / "lose-receipt").exists():
            raise httpx.ReadTimeout("lost")
        return httpx.Response(200, headers=ids)
    assert request.method == "GET"
    if not path.exists():
        return httpx.Response(404)
    if str(request.url) == apimaster.RECEIPT:
        return httpx.Response(
            200,
            headers=ids,
            json={
                "data": {
                    "status": "accepted",
                    "customer_billing": {"final": True, "net_amount": "0.034"},
                }
            },
        )
    assert str(request.url) == apimaster.RECEIPT + "/response"
    if (root() / "delay-image").exists():
        with (root() / ("reads-" + digest(key))).open("ab") as reads:
            reads.write(b"1")
            if reads.tell() == 1:
                return httpx.Response(202, headers=ids)
    data = io.BytesIO()
    Image.new("RGB", (960, 540), (100 * int(path.read_text()), 140, 60)).save(data, "PNG")
    return httpx.Response(
        200, headers=ids, json={"data": [{"b64_json": base64.b64encode(data.getvalue()).decode()}]}
    )


def endpoint(**options):
    return outbound_http_client(transport=httpx.MockTransport(wire), **options)


def binding(data):
    return UUID(data["credential"]), data["revision"]


def record():
    return json.loads((root() / "replay.json").read_text())


async def inspect(db, fence, agent_id, skill):
    data = record()
    row = data["skills"].get(str(skill.id))
    if not row:
        return None
    connections = ()
    if row["image"]:
        current = await db.scalar(
            select(Credential)
            .join(SkillCredentialBinding, SkillCredentialBinding.credential_id == Credential.id)
            .where(
                SkillCredentialBinding.skill_id == skill.id,
                SkillCredentialBinding.user_id == skill.user_id,
                SkillCredentialBinding.requirement_key == "image_endpoint",
            )
        )
        if current:
            connections = ((current.id, current.connection_revision),)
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
        connections,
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
            id=uuid4(),
            definition_key="openai_compatible",
            name="fixture",
        )
        await seal(cred, {"base_url": apimaster.BASE, "api_key": "fixture-only"}, db=db)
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
                SimpleNamespace(binding=binding(data)),
                verdicts,
                slug,
                kind,
                settings.document_diagram_image
                if kind == "diagram"
                else settings.document_studio_image,
            )
            skill = await db.get_one(Skill, ctx.descriptors[slug].id)
            skill.storage_path = "replay/" + slug
            if kind == "image":
                skill.credential_requirements = IMAGE_SKILL_REQUIREMENTS
                db.add(
                    SkillCredentialBinding(
                        skill_id=skill.id,
                        user_id=agent.user_id,
                        requirement_key="image_endpoint",
                        credential_id=cred.id,
                    )
                )
                (root() / "contracts.json").write_text(
                    json.dumps(
                        [
                            {
                                "credential_id": str(cred.id),
                                "revision": cred.connection_revision,
                                "account": "test-account",
                                "version": "fixture",
                                "maximum_usd": "0.04",
                                "expires_at": data["until"],
                                "sizes": ["1536x864"],
                                "operations": ["generations"],
                                "evidence_sha256": "a" * 64,
                                "inline_result": True,
                            }
                        ]
                    )
                )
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
                        "model": apimaster.MODEL,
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
    if text == "모델 연결 확인" or text.startswith("로그인 만료 확인 "):
        if text.startswith("로그인 만료 확인 "):
            from openai import AuthenticationError

            marker = root() / ("login-" + digest(text))
            if not marker.exists():
                marker.touch()
                raise AuthenticationError(
                    "fixture",
                    response=httpx.Response(
                        401, request=httpx.Request("POST", "https://model.invalid")
                    ),
                    body={},
                )
        return ChatResult(
            generations=[
                ChatGeneration(
                    message=AIMessage(
                        content="모델을 다시 연결했어요.",
                        usage_metadata=TOKEN_USAGE_METADATA.copy(),
                    )
                )
            ]
        )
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

    if mode in ("parallel", "reconnect"):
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
                for prompt in (PHOTO if mode == "parallel" else PHOTO[:1])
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
    settings.image_model_contracts_file = str(root() / "image-rates.json")
    settings.skill_apimaster_contracts_file = str(root() / "contracts.json")
    image_model_wire.outbound_http_client = endpoint
    E2EScriptedChatModel._generate = generate
    if sys.argv[1] == "seed":
        asyncio.run(seed(sys.argv[2]))
    elif sys.argv[1] == "-m":
        sys.argv = sys.argv[2:]
        runpy.run_module(sys.argv[0], run_name="__main__", alter_sys=True)
