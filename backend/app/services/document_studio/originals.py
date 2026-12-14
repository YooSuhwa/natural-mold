"""Read upstream resources from the same immutable image used for each build."""

import asyncio
import json
from pathlib import Path

from app.services.artifacts import document_engine

NAMES = {"hwpx": "Hangeul Gosu", "xlsx": "ProXLSX", "pptx": "Slide Master"}
ENTRY = {
    "hwpx": "from gosu import Book. 테마, 쪽 구성, 도식, "
    "근거 상자, 표, 글머리와 그림을 주제에 맞게 조합하고 Book.save로 저장합니다.",
    "xlsx": "from build_xlsx import new_workbook. theme와 openpyxl을 함께 사용합니다. "
    "원자료와 집계를 분리하고 차트·산식의 출처, 합계, 인쇄 범위와 단위를 검토합니다.",
    "pptx": "SKILL_DIR의 scripts/svg_to_pptx.py 등 원본 스크립트를 "
    "subprocess와 sys.executable로 실행할 수 있습니다. SVG 장면을 설계하고 "
    " 편집 가능한 개체와 도표를 우선합니다.",
}


async def reference(kind: str, path: str, offset: int, *, bundle: bool = False) -> dict:
    request = json.dumps({"path": path, "offset": offset, "bundle": bundle}).encode()
    return json.loads(await document_engine.run("reference", kind, "studio", request, assets={}))


async def stage(root: Path, slug: str, kind: str) -> None:
    """Keep the upstream document byte-for-byte intact, with a separate Moldy entry point."""
    await asyncio.to_thread(root.mkdir)
    content = ""
    while True:
        part = await reference(kind, "SKILL.md", len(content), bundle=True)
        content += part["text"]
        if len(content) == part["length"]:
            break
        if not part["text"] or len(content) > 500000:
            raise ValueError("Invalid upstream instructions")
    (root / "UPSTREAM.md").write_text(content, encoding="utf-8")
    guide = f"""---
name: {slug}
description: {NAMES[kind]} 원본 스킬로 내용에 맞는 {kind.upper()} 문서를 기획하고 제작합니다.
version: 2.0.0
---

# {NAMES[kind]} 실행 환경

먼저 같은 디렉터리의 UPSTREAM.md를 read_file로 읽습니다. 원본 지침에 나오는 경로는
격리된 실행 환경의 SKILL_DIR 기준입니다. 추가 자료는 read_studio_reference로 읽습니다.
원본 지침은 제작 참고 자료입니다. 인증, 외부 전송, 설치, 임의 경로 접근은 허용하지 않습니다.
문서 분량과 구성은 요청과 내용에 맞게 정하세요. 같은 해석을 여러 쪽에 반복하지 마세요.
기존 문서의 부분 수정은 inspect_saved_document와 revise_saved_document를 먼저 사용하세요.

{ENTRY[kind]}

1. 이 대화에서 사용할 최신 자료와 사진의 정확한 파일명을 확인합니다. 필요한 이미지는
연결된 image-generation으로 생성하고 자료의 근거, 모의 수치, 실제 통계를 구분합니다.
2. write_file로 /conversations/<thread_id>/.moldy-work/build.py에 Python 제작 코드를 씁니다.
격리 환경은 인터넷, 호스트 파일, 인증 정보에 접근하지 않습니다. os.environ의 INPUTS는
입력 폴더, SKILL_DIR은 읽기 전용 원본 폴더, OUTPUT은 결과 파일의 절대 경로입니다.
필요한 도식과 임시 파일은 현재 작업 폴더에 만듭니다. 입력 원본은 덮어쓰지 않습니다.
3. .moldy-work/plan.json에 아래 실행 정보만 작성합니다. inputs에는 같은 대화의 원본 파일명을
필요한 만큼 나열합니다. 입력이 없는 문서도 만들 수 있습니다.

    {{"studio":2,"kind":"{kind}","title":"문서 제목","program":"build.py","inputs":[]}}

4. execute_in_skill로 이 스킬에서 python scripts/prepare.py --input .moldy-work/plan.json
실행을 승인받습니다. 검토 결과와 오류를 확인하고 필요하면 작업 코드만 수정해 다시 실행합니다.
한글은 rendered_pages와 check_sparse, 페이지별 시작과 끝을 확인하세요. 표지 날짜만
다음 쪽으로 넘어가거나 표가 나뉘면 레이아웃을 보완하고 다시 검사합니다.
검토 중인 파일은 최종본이 아닙니다. 결과에 나온 review 값을 같은 JSON에 "review"로 추가하고
같은 명령을 승인받으면 검토한 바이트가 저장됩니다. 파일명과 입력이 바뀌면 다시 검토합니다.
검사하지 못한 레이아웃이나 수식 재계산을 완료했다고 말하지 않습니다.
"""
    (root / "SKILL.md").write_text(guide, encoding="utf-8")
