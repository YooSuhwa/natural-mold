"""Read upstream resources from the same immutable image used for each build."""

import asyncio
import json
from pathlib import Path

from app.services.artifacts import document_engine

NAMES = {"hwpx": "Hangeul Gosu", "xlsx": "ProXLSX", "pptx": "Slide Master"}
ENTRY = {
    "hwpx": "from gosu import Book. 테마, 쪽 구성, 도식, "
    "근거 상자, 표, 글머리와 그림을 주제에 맞게 조합하고 Book.save로 저장합니다.",
    "xlsx": "import os. "
    "from build_xlsx import new_workbook. theme와 openpyxl을 함께 사용합니다. "
    "원자료와 집계를 분리하고 차트·산식의 출처, 합계, 단위, 인쇄할 영역을 검토합니다.",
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

Book.table(cols, header, rows)의 cols는 mm 폭 배열이나 None입니다. tb는 기본으로 제공되지 않습니다.
행을 정렬할 표는 merge_labels=False로 두고 마지막에 합계를 넣으세요. unit에는 단위만 넣습니다.
글·표와 그림이 겹치지 않도록 b.figure(path, 155) 그림은 해당 쪽 맨 마지막에 놓고 캡션은 앞에 둡니다.
b.cover가 있으면 출력 1쪽은 cover, b.page(1)은 그 다음 쪽입니다. cover에 사진을 넣을 때는
scene에 입력 사진 파일 경로를 넘기고 핵심 수치는 다음 쪽에 두면 하단 잘림을 피할 수 있습니다.
기본 세로 막대 차트는 b.caption('제목') 다음에 b.colchart(['A'], [[12]], note='출처')로 그립니다.
colchart는 bars와 달리 caption, source를 받지 않습니다.
b.page(n)은 쪽마다 한 번, b.chapter, b.bars([(이름,수치)],unit='%'), b.flow([(제목,설명)]) 등은
내용에 따라 고릅니다. 넓은 하단 여백, 잘림, 쪽 분리, 표 안 줄바꿈을 검사하세요. 표 본문은
row_h=9.0부터 맞춥니다. 회차·날짜·수량·합계와 비교 표현을 최신 표와 대조합니다.
원본에 있는 ○○, [확인] 등 빈칸 표기는 쓰지 않습니다. 확인되지 않은 값은 '미정'이나
'확인 필요'로 쓰고, 인용한 자료는 실제로 읽은 원문 링크와 함께 적습니다.
제목이나 출처가 길면 한 줄씩 따로 쓰고, 표 안 설명은 셀 높이를 충분히 확보하세요.""",
    "xlsx": """import os
    from build_xlsx import new_workbook
    wb = new_workbook(theme='korean_corp', first_sheet='분석')
    ws = wb.active
    wb.save(os.environ['OUTPUT'])

이 환경에는 LibreOffice, save_and_validate용 재계산기, OUTPUT_PATH가 없습니다.
wb.save(os.environ["OUTPUT"])를 사용하세요.
셀을 편집할 파일은 단일 시트를 권합니다. 날짜는 실제 날짜 또는 YYYY-MM-DD로 적습니다.
셀 참조와 셀 간 사칙연산, ABS(A1-B1), 세로 SUM·COUNT·COUNTA,
IFERROR(A1/B1,0), IF(A1>=0.85,"높음","보통"),
IF(ABS(A1)<=2,"범위 안","범위 밖"), COUNTIF(A1:A5,"A*")의 결과는 몰디가 계산합니다.
IF에서 비교할 값은 같은 시트의 숫자 셀도 됩니다. 예: IF(K2<=$J$1,"A",IF(K2<=$J$2,"B","C")).
위에 없는 함수나 식은 현재 이 환경에서 검산할 수 없습니다.
요청한 지표를 유지하며 지원하는 수식으로 구성하세요.
스타일은 데이터 영역과 합계에 맞추고 숫자 열을 충분히 넓힙니다. 비율은 백분율로 표시합니다.
조건부 색은 FormulaRule(formula=['$G6>=0.85'],fill=...) 같이 해당 행의 비율을 참조하세요.
병합한 셀의 값을 참조할 때는 반드시 왼쪽 위 칸을 씁니다. 예를 들어 I2:J2는 $I$2입니다.
저장 전에 모든 색상 구간의 경계와 실제 기준 셀의 주소를 대조하세요.""",
    "pptx": """16:9 예시. 프로젝트 폴더는 deck_ppt169_YYYYMMDD 형태, svg_output에
01.svg부터 순서대로 둡니다. viewBox와 width,height는 1280x720 기준입니다.
spec_lock.md에는 '## pptx_structure'와 다음 줄 '- mode: flat'을 둡니다.
    subprocess.run([sys.executable, os.environ['SKILL_DIR']+'/scripts/svg_to_pptx.py',
      str(project), '-o', os.environ['OUTPUT'], '--native-objects', '--no-embed-fonts'],check=True)
제목은 편집 가능한 한 줄짜리 text로, 사진은 가로세로 비율을 지켜 알맞게 잘라 쓰세요.
차트 값 축 레이블은 show_value_axis_labels를 사용합니다. axes는 지원하지 않습니다.
기본 세로 막대는 아래 SVG 그룹만으로 차트와 내장 통합 문서가 만들어집니다.
<g id="compare" data-pptx-native="chart">
<metadata data-pptx-native="chart">
{"x":190,"y":164,"width":900,"height":444,"type":"column","categories":["서부","동부"],
"series":[{"name":"승객","values":[122,209]}],"show_value_axis_labels":true}
</metadata>
<rect x="375" y="364" width="180" height="244" fill="#6D39DF"/>
<rect x="685" y="190" width="180" height="418" fill="#4E4862"/>
</g>
예시의 이름과 값은 모두 실제 자료로 바꾸고 미리보기 막대도 그 값에 맞추세요.
다른 차트나 특수 옵션이 필요할 때만 references/native-objects.md를 참고합니다.
먼저 공통부를 초안으로 남기고 각 장을 짧게 나누어 직전 base로 이어서 작성하세요.
원본 사진을 입력에서 읽고 JPEG로 최적화하세요. 표와 차트 데이터는 최신 저장본과 대조합니다.""",
}


def runtime_guide(kind: str) -> str:
    """Supply the same local execution contract when the tool opens the original directly."""
    return (
        f"{ENTRY[kind]}\n{EXAMPLES[kind]}\n"
        "원본의 제작 원칙을 따르고 다음 실행 방법을 사용하세요. 새 파일은 "
        f"compose_studio_draft(kind='{kind}', title=확장자 없는 제목, inputs=입력 파일명 목록, "
        "code=파이썬 코드)로 작성합니다. os.environ['INPUTS']는 입력 폴더, "
        "os.environ['SKILL_DIR']은 원본 폴더, os.environ['OUTPUT']은 저장 경로입니다. "
        "긴 코드는 직전 draft 값을 base로 주고 code만 한 번에 한 부분씩 추가하세요. "
        "이미 읽은 자료는 다시 열지 말고 필요한 규격만 확인한 후 제작합니다. "
        "작성 중에는 complete=false로 두고 실행하지 마세요. 요청한 내용을 표지부터 본문까지 "
        "다 작성한 뒤 마지막에 결과를 OUTPUT에 저장하고 complete=true로 마무리하세요. "
        "반환된 command로만 검토하고, 검토 결과의 next 명령으로 저장합니다. "
        "승인이 거절되면 중단합니다. 기존 저장본의 수정은 inspect_saved_document와 "
        "revise_saved_document를 사용하세요."
    )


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
2. 새 문서는 compose_studio_draft로 채팅 안에서 Python 코드를 작성합니다.
첫 호출에는 kind="{kind}", title(확장자 제외), inputs(이 대화의 입력 파일명 배열), code를 줍니다.
os.environ의 INPUTS는 입력 폴더,
SKILL_DIR은 읽기 전용 원본 폴더, OUTPUT은 결과 파일의 절대 경로입니다.
인터넷·인증 정보·호스트 파일을 사용할 수 없습니다. 생성된 이미지의 파일명을 그대로 쓰세요.
긴 코드는 2천 자 안팎으로 끊어 직전 draft 값을 base로 주고 code만 이어 씁니다.
고칠 때는 base와 한 번만 나오는 old, 교체할 code를 줍니다. 같은 초안을 동시에 수정하지 마세요.
제작 코드와 계획 JSON을 별도 파일에 쓰지 않습니다. 예전 파일형 초안을 이어 쓸 때만 이전의
python scripts/prepare.py --input .moldy-work/plan.json 방식과 review 필드를 유지합니다.
3. 표지나 공통부 같은 중간 단계에는 complete=false를 주고 실행하지 마세요.
모든 쪽과 최종 OUTPUT 저장 코드를 갖춘 마지막 호출만 complete=true로 검토를 준비하세요.
command가 없으면 직전 draft를 base로 이어 씁니다.
반환된 command 그대로 실행하고 승인을 요청받으면 결정을 기다립니다.
오류가 있으면 해당 초안을 고치고 다시 검사합니다. 거절된 작업을 다시 요청하지 마세요.
한글은 rendered_pages와 check_sparse, 페이지별 시작과 끝을 확인하세요. cover에 기관과 날짜를
사진보다 먼저 넣고 표가 나뉘거나 본문이 잘렸다면 레이아웃을 고치세요.
4. 검토본은 아직 완성본이 아닙니다. 검토가 끝나면 next에 나온 명령을 그대로 실행합니다.
승인이 필요하면 결정을 기다립니다.
published가 true인 뒤 inspect_saved_document(metadata_only=true)로 새 파일과 버전을 확인합니다.
승인 대기, 검토본, 실패 상태를 저장 완료와 구분하고 실제 파일이 없으면 완료를 주장하지 마세요.
검사하지 못한 레이아웃이나 계산하지 못한 식을 완료했다고 말하지 않습니다.
"""
    (root / "SKILL.md").write_text(guide, encoding="utf-8")
