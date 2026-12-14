---
name: hwpx-studio
description: 엑셀 스튜디오의 최신 분석표와 조사 결과로 사진, 한글 표, 차트, 실행 계획이 담긴 3쪽짜리 HWPX 보고서를 만듭니다. Korean research brief with evidence and an action plan.
version: 1.0.0
---

# 한글 스튜디오

기존 파일의 수정은 이 스킬로 다시 만들지 않습니다. 채팅에서 inspect_saved_document로 저장본의 버전과 위치를 확인하고 revise_saved_document로 요청한 부분만 수정하세요. 작업 폴더에 없어도 이 대화에서 만든 문서를 조회할 수 있습니다.

1. 조사한 두 가지 사실과 실제 출처를 확인합니다. 시점과 단위, 모의 값 여부를 분명히 적으세요. 담당자와 수치를 임의로 채우지 않습니다. 입력 정보가 부족하면 필요한 사항을 묻습니다.
2. workbook에 **이 채팅에 저장된 엑셀 스튜디오 분석표 파일 이름**을 확장자까지 그대로 씁니다. 수정된 표를 복사해 다시 쓰지 마세요. 실행 시 최신 버전에서 표와 차트를 가져옵니다. focus는 표 첫 열의 항목 하나입니다.
3. 장소나 제품의 모습을 보여 주는 사진이 필요하면 연결된 image-generation 스킬로 가로 구도의 이미지를 먼저 만드세요. 중앙 3:2 영역에 피사체를 두고 수치와 문구는 한글 문서에 직접 씁니다. 이미지 생성 승인이 없으면 작업을 멈추고, 사진을 생략해도 되는지 확인합니다. 저장된 생성 이미지의 파일 이름만 image에 지정하세요. 사진이 필요하지 않으면 image 필드를 생략합니다.
4. 1쪽은 주제와 판단 근거, 2쪽은 분석표와 차트의 해석, 3쪽은 실행 일정과 판단 기준입니다. 제목은 확장자 없이 40자 이내의 한글, 영문, 숫자, 공백, 괄호, 밑줄과 하이픈만 씁니다. headline과 source는 26자, summary와 insight는 86자, finding과 decision은 50자 이내입니다. evidence 2건, steps 3건을 씁니다. 기간은 12자, 행동과 확인 지표는 각 26자 이내로 짧게 적습니다. 필요하면 단계마다 detail을 50자 이내로 추가합니다.

예시 형식의 모든 값은 실제 자료에 맞춰 바꾸세요.

```json
{"title":"운영 검토","document":{"studio":1,"kind":"hwpx","workbook":"지역별 이용 현황.xlsx","image":"image-example.png","headline":"방문이 긴 지역부터 살펴봅니다","summary":"세 지역의 운영 시간을 비교했습니다.","evidence":[{"source":"시설 현황표","finding":"세 지점의 면적이 다릅니다."},{"source":"운영 일지","finding":"지점마다 문의 유형이 다릅니다."}],"focus":"대전","insight":"대전은 방문 한 번에 머무는 시간이 가장 깁니다.","steps":[{"period":"1주","action":"기준 정리","check":"조사 범위"},{"period":"2주","action":"방문 기록","check":"체류 시간","detail":"같은 시간대의 방문 기록을 비교합니다."},{"period":"3주","action":"결과 검토","check":"방문 빈도"}],"decision":"누적 시간과 문의 건수를 함께 검토합니다."}}
```

write_file로 `/conversations/<thread_id>/.moldy-work/report.json`에 JSON만 씁니다. execute_in_skill에서 이 스킬의 디렉터리를 지정하고 `python scripts/prepare.py --input .moldy-work/report.json` 실행 승인을 요청하세요. 표, 차트, 사진과 쪽별 내용이 검사됩니다. checked가 true인 파일만 안내합니다. 원본 변경이나 검증 오류가 발생하면 사용자에게 알리고 원본을 다시 확인하세요. 기존 보고서 수정이나 양식 작성에는 해당 문서의 편집 기능을 사용합니다.
