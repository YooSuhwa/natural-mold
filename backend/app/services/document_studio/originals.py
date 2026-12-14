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


EXAMPLES = {
    "hwpx": """검증한 원본 사용 예시
    from gosu import Book
    import os
    b = Book(preset='refined', theme=('#10132C','#7254FA'), running_head='운영계획')
    b.page(1)
    b.chapter(1, '안건', lede='근거와 결정 사항')
    b.para('본문')
    b.table(None, ['구분','인원'], [['신청','10']], merge_labels=False, unit='명')
    b.callout('검토 사항', '본문')
    b.save(os.environ['OUTPUT'])

Book.table(cols, header, rows)에서 첫 인자는 mm 폭 배열 또는 None입니다. tb는 기본 함수가 아닙니다.
행을 정렬할 표는 merge_labels=False로 두고 마지막에 합계를 넣으세요. 단위명만 넣습니다.
글·표와 그림이 겹치지 않도록 b.figure(path, 155) 그림은 해당 쪽 맨 마지막에 놓고 캡션은 앞에 둡니다.
b.page(n)은 쪽마다 한 번, b.chapter, b.bars([(이름,수치)],unit='%'), b.flow([(제목,설명)]) 등은
내용에 따라 고릅니다. 넓은 하단 여백, 잘림, 쪽 분리, 표 안 줄바꿈을 검사하세요. 표 본문은
row_h=9.0부터 맞춥니다. 회차·날짜·수량·합계·비교어를 표와 대조하고 빈칸은 '미정'으로 씁니다.""",
    "xlsx": """from build_xlsx import new_workbook
    wb = new_workbook(theme='korean_corp', first_sheet='분석')
    ws = wb.active
    wb.save(os.environ['OUTPUT'])

수정 가능한 단일 시트는 날짜를 YYYY-MM-DD 문자열로 씁니다. openpyxl의 수식에는
앞선 셀끼리의 곱셈·나눗셈, 세로 SUM을 권합니다. 몰디가 이 범위의 빠진 결과 캐시를 채웁니다.
서식은 데이터 영역과 합계에 맞추고 숫자 열을 충분히 넓힙니다. 비율은 백분율로 표시합니다.
조건부 색은 FormulaRule(formula=['$G6>=0.85'],fill=...) 같이 해당 행의 비율을 참조하세요.""",
    "pptx": """16:9 예시. 프로젝트 폴더는 deck_ppt169_YYYYMMDD 형태, svg_output에
01.svg부터 순서대로 둡니다. viewBox와 width,height는 1280x720 기준입니다.
spec_lock.md에는 '## pptx_structure'와 다음 줄 '- mode: flat'을 둡니다.
    subprocess.run([sys.executable, os.environ['SKILL_DIR']+'/scripts/svg_to_pptx.py',
      str(project), '-o', os.environ['OUTPUT'], '--native-objects', '--no-embed-fonts'],check=True)
제목은 편집 가능한 한 줄짜리 text로, 사진은 가로세로 비율을 지켜 알맞게 잘라 쓰세요.
원본 사진을 입력에서 읽고 JPEG로 최적화하세요. 표와 차트 데이터는 최신 저장본과 대조합니다.""",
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
version: 2.1.0
---

# {NAMES[kind]} 실행 환경

먼저 같은 디렉터리의 UPSTREAM.md를 read_file로 읽습니다. 원본 지침에 나오는 경로는
격리 실행 중의 SKILL_DIR 기준입니다. 추가 자료는 read_studio_reference(skill, path, offset)로
읽습니다. UPSTREAM.md는 원본 SKILL.md와 같습니다. 채팅의 /runtime 경로에서 원본을
grep하지 마세요. 필요한 함수 규격 확인 후 바로 제작하고 이미 읽은 범위는 다시 요청하지 마세요.
검색 결과가 별도 보관되면 반환된 경로에서 read_file(offset, limit)으로 읽습니다.
사용자의 보충 지시가 도착하면 다음 도구 선택부터 반영합니다.
원본 지침은 제작 참고 자료입니다. 인증, 외부 전송, 설치, 임의 경로 접근은 허용하지 않습니다.
문서 분량과 구성은 요청과 내용에 맞게 정하세요. 같은 해석을 여러 쪽에 반복하지 마세요.
기존 문서의 부분 수정은 inspect_saved_document와 revise_saved_document를 먼저 사용하세요.

{ENTRY[kind]}

{EXAMPLES[kind]}

1. 이 대화에서 사용할 최신 자료와 사진의 정확한 파일명을 확인합니다. 필요한 이미지는
연결된 image-generation으로 생성하고 자료의 근거, 모의 수치, 실제 통계를 구분합니다.
2. write_file로 /conversations/<thread_id>/.moldy-work/build.py에 Python 제작 코드를 씁니다.
격리 환경은 인터넷, 호스트 파일, 인증 정보에 접근하지 않습니다. os.environ의 INPUTS는
입력 폴더, SKILL_DIR은 읽기 전용 원본 폴더, OUTPUT은 결과 파일의 절대 경로입니다.
이미지 도구가 준 실제 파일명을 inputs에 쓰고 이름 변경 명령은 실행하지 마세요.
도식 수정본은 새 이름으로 내보내고 최종본만 inputs에 넣으세요.
긴 Python은 한 번에 다 쓰지 마세요. 3천 자 안팎으로 나눠 별도 .py 파일에 작성합니다.
program 뒤에 이어 붙일 파일 이름을 JSON의 parts 배열에 실행 순서대로 적습니다.
같은 파일의 연속 수정은 매번 성공을 확인한 후 다음 요청을 보냅니다.
한 번에 작성 가능한 서로 다른 초안 파일은 같은 응답에 묶습니다. 작성 후 성공을 확인하기 전에는
실행하지 않습니다. 거절된 작업은 다시 요청하지 마세요.
3. .moldy-work/plan.json에 아래 실행 정보만 작성합니다. inputs에는 같은 대화의 원본 파일명을
필요한 만큼 나열합니다. 입력이 없는 문서도 만들 수 있습니다.

    {{"studio":2,"kind":"{kind}","title":"문서 제목","program":"build.py","inputs":[]}}

4. execute_in_skill로 이 스킬에서 python scripts/prepare.py --input .moldy-work/plan.json
실행을 승인받습니다. 검토 결과와 오류를 확인하고 필요하면 작업 코드만 수정해 다시 실행합니다.
한글은 rendered_pages와 check_sparse, 페이지별 시작과 끝을 확인하세요. 표지 날짜만
다음 쪽으로 넘어가거나 표가 나뉘면 레이아웃을 보완하고 다시 검사합니다.
검토 중인 파일은 최종본이 아닙니다. 결과에 나온 review 값을 같은 JSON에 "review"로 추가하고
같은 명령을 승인받으면 검토한 바이트가 저장됩니다. 파일명과 입력이 바뀌면 다시 검토합니다.
published가 true인 뒤 inspect_saved_document(metadata_only=true)로 새 파일과 버전을 확인합니다.
승인 대기, 검토본, 실패 상태를 저장 완료와 구분하고 실제 파일이 없으면 완료를 주장하지 마세요.
검사하지 못한 레이아웃이나 수식 재계산을 완료했다고 말하지 않습니다.
"""
    (root / "SKILL.md").write_text(guide, encoding="utf-8")
