# ruff: noqa: E501  -- Embedded authoring scripts and AG-UI fixture preserve the plan verbatim.
"""Input and resume tests for 092eb1743. Optional isolated Docker studio test."""

import json
import re
import shlex
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from pydantic import BaseModel

from app.agent_runtime.skill_execution_policy import _prepare_skill_subprocess_args
from app.agent_runtime.skill_executor import _create_skill_execute_tool
from app.authz.org_context import OrgContext
from app.marketplace.skill_runtime import SkillToolContext
from app.services.document_studio import chat_draft as drafts
from app.tools.saved_documents import revision_tools

PHOTO = ("자전거 보관소 전경", "주차 안내 표지")
XLSX = """import os
from build_xlsx import new_workbook
wb = new_workbook(theme='korean_corp', first_sheet='실적')
ws = wb.active
for row in [('구역','이용 건수'),('동부',12),('서부',18),('합계','=SUM(B2:B3)')]:
    ws.append(row)
for key in ['A','B']:
    ws.column_dimensions[key].width = 24
wb.save(os.environ['OUTPUT'])"""
DIAGRAM = """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<title>운영 절차</title><style>body{margin:0;background:white}svg{display:block}</style>
</head><body><svg xmlns="http://www.w3.org/2000/svg" width="960" height="280"
viewBox="0 0 960 280" role="img" aria-label="접수 후 확인하고 완료">
<rect x="0" y="0" width="960" height="280" fill="white"/>
<g fill="#164c46"><rect x="40" y="78" width="240" height="124" rx="12"/>
<rect x="360" y="78" width="240" height="124" rx="12"/>
<rect x="680" y="78" width="240" height="124" rx="12"/>
<path d="M300 135h24v-9l18 14-18 14v-9h-24z M620 135h24v-9l18 14-18 14v-9h-24z"/></g>
<g font-family="sans-serif" font-size="36" text-anchor="middle" fill="white">
<text x="160" y="152">접수</text><text x="480" y="152">확인</text>
<text x="800" y="152">완료</text></g></svg></body></html>"""
PPTX = """import os,sys,subprocess
from pathlib import Path
p=Path('deck_ppt169_20261217')
svg=p/'svg_output'
svg.mkdir(parents=True,exist_ok=True)
(p/'spec_lock.md').write_text('## pptx_structure\\n- mode: flat\\n')
for n,title in enumerate(['이용 실적 30건','동부 12건 · 서부 18건','접수 → 확인 → 완료'],1):
    (svg/f'{n:02}.svg').write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720"><rect width="1280" height="720" fill="#fff"/><text x="100" y="360" font-size="48" fill="#164c46">{title}</text></svg>')
subprocess.run([sys.executable,os.environ['SKILL_DIR']+'/scripts/svg_to_pptx.py',str(p),'-o',os.environ['OUTPUT'],'--native-objects','--no-embed-fonts'],check=True)"""


def report(names):
    return """import os
from gosu import Book
from pathlib import Path
pictures=PICTURES
b=Book(preset='refined',theme=('#10132C','#7254FA'),running_head='운영 보고서')
sections=['조사 범위','동부 이용','서부 이용','합계 검산','현장 전경','안내 표지','접수 절차','확인 항목','운영 기준','검토 결과']
focus=[
 ('자료의 범위','이 자료는 자전거 보관소의 구역별 이용 기록을 검토하는 예시입니다. 기록은 동부와 서부 두 구역으로 나뉩니다.','이용 건수는 방문자 수와 다릅니다. 한 사람이 여러 번 이용할 수 있어 고유 이용자 수로 해석하지 않습니다.'),
 ('동부 기록','동부는 12건으로 전체 이용 기록의 40%입니다. 실적 시트의 첫 번째 자료 행에서 수치를 확인합니다.','총합에 동부 실적을 한 번만 포함합니다. 두 구역의 이용 조건이 같다는 근거가 없어 성과 순위는 매기지 않습니다.'),
 ('서부 기록','서부는 18건으로 전체 이용 기록의 60%입니다. 실적 시트에서 구역 이름과 숫자가 한 행에 있는지 확인합니다.','동부보다 6건 많습니다. 기록 기간과 보관소 규모가 제시되지 않아 차이의 원인은 단정하지 않습니다.'),
 ('수식 확인','실적 시트는 두 자료 행에 있는 숫자를 더해 전체 이용 건수를 계산합니다. 합계 행 자체는 더하지 않습니다.','30건에서 서부의 18건을 빼면 동부의 12건이 남습니다. 두 구역의 비중도 40%와 60%로 합계가 100%입니다.'),
 ('사진의 용도','보관소 전경은 이용자에게 시설을 설명할 때 쓸 예시입니다. 실제 현장을 촬영한 기록으로 해석하지 않습니다.','사진을 바꿀 때는 연결한 파일의 버전을 확인합니다.'),
 ('표지 확인','주차 안내 표지 예시입니다. 이용 안내를 검토할 때는 표지의 문구와 실제 운영 지침을 별도로 대조합니다.','표지 그림만으로 주차 가능 구역을 판단하지 않습니다.'),
 ('절차 확인','이용 기록을 접수하고 두 구역의 값을 확인합니다. 검산한 값이 일치하면 처리를 완료합니다.','도식의 읽는 순서는 왼쪽에서 오른쪽입니다.'),
 ('대조 순서','구역별 행의 숫자, 합계 수식, 본문과 발표 자료의 표시값을 차례로 확인합니다. 한 곳이라도 다르면 저장을 보류합니다.','수정 요청을 받으면 원본의 최신 버전인지 확인한 뒤 해당 항목만 고칩니다. 이전에 만든 PDF는 변경하지 않습니다.'),
 ('자료 관리','보고서를 저장할 때 참조한 엑셀과 그림의 파일 버전을 함께 기록합니다. 그 뒤 원본이 바뀌면 적용 여부를 다시 확인합니다.','보고서와 발표 자료는 각각 별도 파일로 다룹니다. 발표 자료는 보고서의 검토를 마친 뒤 확정된 숫자로 작성합니다.'),
 ('검토 결론','동부 12건과 서부 18건을 합산한 값은 30건입니다. 발표의 첫 장에는 합계가, 둘째 장에는 두 구역의 실적이 들어갑니다.','마지막 장에는 접수와 확인, 완료 순서가 들어갑니다. 산출물을 전달하기 전 각 페이지의 수치와 표를 다시 확인합니다.')]
for i,title in enumerate(sections,1):
    b.page(i)
    b.chapter(i,title,lede='운영 현황 검토 1차')
    b.para('모의 운영 기록은 동부 12건과 서부 18건으로 총 30건입니다.')
    b.table(None,['구역','이용 건수'],[['동부','12'],['서부','18'],['합계','30']],merge_labels=False,unit='건')
    label,body,detail=focus[i-1]
    b.para(body)
    b.para(detail)
    b.callout(label, title+"에 필요한 수치와 자료를 확인합니다.")
    if i not in (5,6,7):
        b.table(None,['확인 항목','산출 근거','결과'],[['동부 비중','12 ÷ 30','40%'],['서부 비중','18 ÷ 30','60%'],['구역 간 차이','18 − 12','6건' ]],merge_labels=False,row_h=13)
        b.para('비중은 각 구역의 이용 건수를 전체 건수로 나눈 값입니다. 구역 간 차이는 서부 건수에서 동부 건수를 뺀 값으로 표시합니다.')
        b.callout('검산 기준','동부와 서부의 비중을 합하면 100%가 됩니다.')
    if i==7:
        b.table(None,['단계','검토할 내용'],[['접수','자료와 대상 구역 대조'],['확인','두 구역의 합계 검산'],['완료','검토한 버전 저장']],merge_labels=False)
    if i in (5,6,7):
        b.figure(str(Path(os.environ['INPUTS'])/pictures[i-5]),150)
b.save(os.environ['OUTPUT'])""".replace("PICTURES", repr(names))


def sequence(cid):
    """Feed real tool results back as dicts. The third field is the counted step or 0."""

    def call(slug, command, n):
        return (
            "execute_in_skill",
            {"skill_directory": f"/runtime/{cid}/skills/{slug}/", "command": command},
            n,
        )

    def compose(kind, title, code, inputs):
        return (
            "compose_studio_draft",
            {"kind": kind, "title": title, "code": code, "inputs": inputs, "complete": True},
            0,
        )

    def review(kind, job, n):
        result = yield call(kind + "-studio", job["command"], n)
        assert result["published"] is False and result["review"]
        return result

    def save(kind, result, n):
        match = re.search(
            r"python scripts/prepare\.py --input draft-[g-v]{32}-[g-v]{64}", result["next"]
        )
        assert match
        saved = yield call(kind + "-studio", match[0], n)
        assert saved["published"] and saved["structure_checked"]
        return saved["file"]

    def pdf(kind, name, n):
        m = yield (
            "inspect_saved_document",
            {"format": kind, "filename": name, "metadata_only": True},
            0,
        )
        assert m["filename"] == name and m["pdf"] and UUID(m["version_id"])
        receipt = yield ("export_saved_pdf", {"filename": name, "version_id": m["version_id"]}, n)
        assert receipt["file"].endswith(".pdf")

    x = yield compose("xlsx", "이용실적", XLSX, [])
    reviewed = yield from review("xlsx", x, 1)
    sheet = yield from save("xlsx", reviewed, 2)
    pictures = []
    for n, prompt in enumerate(PHOTO, 3):
        r = yield call(
            "image-generation",
            shlex.join(
                [
                    "python",
                    "scripts/generate_image.py",
                    "--prompt",
                    prompt,
                    "--model",
                    "gpt-image-2",
                    "--aspect-ratio",
                    "16:9",
                    "--image-size",
                    "1K",
                ]
            ),
            n,
        )
        pictures.append(r["file"])
    d = yield compose("diagram", "운영절차", DIAGRAM, [])
    diagram = yield call("diagram-design", d["command"], 5)
    pictures.append(diagram["file"])
    assert len(set(pictures)) == 3
    h = yield compose("hwpx", "운영보고서", report(pictures), [sheet, *pictures])
    for n in range(6, 10):
        if n > 6:
            h = yield (
                "compose_studio_draft",
                {
                    "base": h["draft"],
                    "old": f"현황 검토 {n - 6}차",
                    "code": f"현황 검토 {n - 5}차",
                    "complete": True,
                },
                0,
            )
        reviewed = yield from review("hwpx", h, n)
    doc = yield from save("hwpx", reviewed, 10)
    yield from pdf("hwpx", doc, 11)
    p = yield compose("pptx", "운영발표", PPTX, [sheet, doc])
    reviewed = yield from review("pptx", p, 12)
    deck = yield from save("pptx", reviewed, 13)
    yield from pdf("pptx", deck, 14)


@pytest.mark.asyncio
async def test_contract(tmp_path):
    cid = uuid4()
    room = str(cid)
    ctx = SkillToolContext(room, tmp_path, tmp_path, tenant_id=uuid4())
    tools = {
        t.name: t
        for t in [
            drafts.composer({"xlsx", "hwpx", "pptx", "diagram"}),
            _create_skill_execute_tool(ctx),
            *revision_tools(OrgContext(uuid4(), ctx.tenant_id, uuid4()), cid, uuid4()),
        ]
    }
    messages = []
    stream = sequence(cid)
    seen = []
    response = None
    while True:
        try:
            name, args, n = stream.send(response)
        except StopIteration:
            break
        tools[name].get_input_schema().model_validate(args)
        call_id = str(uuid4())
        with drafts.chat(room, messages):
            if name == "compose_studio_draft":
                response = await tools[name].ainvoke(args)
                assert "command" in response, response
            elif name == "inspect_saved_document":
                response = {"filename": args["filename"], "pdf": True, "version_id": str(uuid4())}
            elif name == "export_saved_pdf":
                assert response and args["version_id"] == response["version_id"]
                response = {"file": args["filename"].rsplit(".", 1)[0] + ".pdf"}
            else:
                argv, error = _prepare_skill_subprocess_args(
                    args["command"], resolved=tmp_path, env={"OUTPUTS_DIR": str(tmp_path)}
                )
                assert not error and argv
                slug = args["skill_directory"].split("/")[-2]
                if n in (3, 4):
                    assert shlex.split(args["command"])[3] == PHOTO[n - 3]
                    response = {"file": "image-" + ("ab"[n - 3] * 20) + ".png"}
                elif n == 5:
                    assert drafts.diagram_source(argv[2], "운영절차") == DIAGRAM.encode()
                    response = {"file": "운영절차.png"}
                else:
                    draft = drafts.prepare(slug, argv[3])
                    compile(draft.code, "author.py", "exec")
                    if n in (2, 10, 13):
                        assert draft.job.review == "a" * 64
                        response = {
                            "file": draft.job.title + "." + draft.job.kind,
                            "published": True,
                            "structure_checked": True,
                        }
                    else:
                        assert draft.job.review is None
                        key = drafts.encode_id("a" * 64)
                        response = {
                            "review": key,
                            "published": False,
                            "next": args["command"] + "-" + key,
                        }
        messages.extend(
            [
                AIMessage(content="", tool_calls=[{"id": call_id, "name": name, "args": args}]),
                ToolMessage(content=json.dumps(response), name=name, tool_call_id=call_id),
            ]
        )
        if n:
            seen.append(n)
            print(n, name, json.dumps(args, ensure_ascii=False))
    assert seen == list(range(1, 15))
    assert len(messages) == 46
    for name in ("이용실적.xlsx", "운영보고서.hwpx", "운영발표.pptx"):
        schema = tools["revise_saved_document"].get_input_schema()
        assert issubclass(schema, BaseModel)
        schema.model_validate(
            {
                "filename": name,
                "version_id": str(uuid4()),
                "updates": [{"index": 0, "before": "예시", "after": "새 값"}],
            }
        )


def test_envelope():
    from ag_ui.core import RunAgentInput

    from app.exceptions import AppError
    from app.services.ag_ui_resume_decisions import _validate_tool_answer

    raw = '{\n  "threadId": "<conversation_id>", "runId": "<new_run_id>",\n  "protocolVersion": "1.0", "messages": [],\n  "resume": [{"interruptId":"<original_interrupt_id>", "status":"resolved",\n              "payload":{"decisions":[{"type":"approve"}]}}]\n}'
    for key in ("conversation_id", "new_run_id", "original_interrupt_id"):
        raw = raw.replace("<" + key + ">", str(uuid4()))
    cmd = json.loads(raw)
    for d in ({"type": "approve"}, {"type": "reject", "message": "사진 생성 취소"}):
        cmd["resume"][0]["payload"]["decisions"] = [d]
        RunAgentInput.model_validate(cmd)
        _validate_tool_answer(d, {"name": "execute_in_skill"}, config={})
    for invalid in ({"scope": "session"}, {"amount": "1.00"}, {"plan_id": "x"}):
        with pytest.raises(AppError):
            _validate_tool_answer(
                {"type": "approve", **invalid}, {"name": "execute_in_skill"}, config={}
            )


@pytest.mark.asyncio
async def test_studio(monkeypatch):
    import base64
    import io
    import os
    import zipfile

    from PIL import Image

    from app.services.artifacts import document_engine as engine
    from app.services.document_studio import authored

    image = os.getenv("TEST_STUDIO_IMAGE")
    if not image:
        pytest.skip("TEST_STUDIO_IMAGE required")
    assert re.fullmatch(r"sha256:[a-f0-9]{64}", image)
    for key, value in {
        "app_env": "dev",
        "document_engine_socket_dir": "",
        "document_editor_enabled": True,
        "artifact_revisions": True,
        "document_studio_image": image,
    }.items():
        monkeypatch.setattr(engine.settings, key, value)
    pics = {}
    for i in range(3):
        b = io.BytesIO()
        Image.new("RGB", (960, 280 if i == 2 else 540), (80 * i, 140, 50)).save(b, "PNG")
        pics[str(i) + ".png"] = base64.b64encode(b.getvalue()).decode()
    inputs = {}
    for kind, code in [
        ("xlsx", XLSX),
        ("hwpx", report(list(pics)).replace("현황 검토 1차", "현황 검토 4차")),
        ("pptx", PPTX),
    ]:
        res = await engine.run(
            "author",
            kind,
            "studio",
            code.encode(),
            assets=dict(inputs, **(pics if kind == "hwpx" else {})),
        )
        assert not res.startswith(b"DIAGNOSTIC"), res[:520]
        data, stats = authored.inspect(res, kind)
        print(kind, stats)
        if kind == "xlsx":
            assert stats["uncached"] == 0
            assert b"<v>30" in zipfile.ZipFile(io.BytesIO(data)).read("xl/worksheets/sheet1.xml")
        if kind == "hwpx":
            pages = json.loads(await engine.run("layout", kind, "studio", data))
            print("pages", len(pages), "sparse", [p["page"] for p in pages if p["check_sparse"]])
            print([(p["content_end_percent"], p["issues"]) for p in pages])
            authored.check_layout(pages)
            assert stats["pictures"] == 3 and len(pages) == 10
            assert all(not p["check_sparse"] and not p["issues"] for p in pages)
        if kind == "pptx":
            assert stats["slides"] == 3
        inputs[
            {"xlsx": "이용실적", "hwpx": "운영보고서", "pptx": "운영발표"}[kind] + "." + kind
        ] = base64.b64encode(data).decode()
