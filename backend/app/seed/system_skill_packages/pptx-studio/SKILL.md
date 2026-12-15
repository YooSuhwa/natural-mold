---
name: pptx-studio
description: 조사 결과, 엑셀 분석표와 한글 보고서로 편집 가능한 PPTX 발표 자료를 만듭니다. PowerPoint decision deck with native charts, an editable table, a three-step timeline and photography.
version: 1.1.1
---

# 발표 스튜디오

기존 파일의 수정은 이 스킬로 다시 만들지 않습니다. 채팅에서 inspect_saved_document로 저장본의 버전과 위치를 확인하고 revise_saved_document로 요청한 부분만 수정하세요. 작업 폴더에 없어도 이 대화에서 만든 문서를 조회할 수 있습니다.

이 채팅에서 엑셀 스튜디오와 한글 스튜디오로 만든 파일을 바탕으로 의사결정용 발표 자료를 만듭니다. workbook과 report에는 확장자까지 포함한 파일 이름을 씁니다. 실행기가 현재 저장된 버전의 표, 차트, 조사 결과와 실행 계획을 직접 읽습니다. 보고서와 분석표가 다르면 불일치를 사용자에게 알리고 최신 수치를 먼저 확인합니다.

- 6장의 제목을 순서대로 하나씩 씁니다. 표지, 조사 근거 두 가지, 첫 번째 수치의 막대 차트, 전체 항목 비교표, 3단계 실행 일정, 결론입니다. 각 제목은 핵심 메시지 하나를 26자 이내로 적습니다. 근거 없는 인과관계나 과장된 숫자는 피하세요.
- 사진은 저장된 생성 이미지의 파일 이름을 지정합니다. 표지의 image는 대상의 전체 모습, 마지막 장의 detail_image는 활용 장면을 권합니다. 대상을 세로 중앙에 담은 8:9 비율로 잘라 사용합니다. 장면이 더 필요하면 image-generation 스킬에 구도와 조명, 피사체를 요청하고 저장된 파일을 확인하세요. 사진이 필요하지 않은 자리는 필드를 생략합니다. 차트와 표, 글자와 도식은 편집 가능한 개체로 남기세요.
- title은 확장자 없이 40자 이내의 한글, 영문, 숫자, 공백, 괄호, 밑줄과 하이픈만 씁니다. 다음 예시는 실제 파일과 근거에 맞춰 바꿉니다.

```json
{"title":"지점 운영 제안","document":{"studio":1,"kind":"pptx","workbook":"지역별 이용 현황.xlsx","report":"운영 검토.hwpx","image":"image-example.png","detail_image":"image-detail.png","titles":["방문 시간으로 본 세 지점","면적과 방문 유형이 다릅니다","서울은 방문 횟수가 가장 많습니다","한 번에 가장 오래 머무는 곳은 대전","세 주에 걸쳐 확인합니다","체류 시간과 문의를 함께 봅니다"]}}
```

write_file로 `/conversations/<thread_id>/.moldy-work/brief.json`에 JSON만 씁니다. execute_in_skill에 이 스킬 디렉터리를 지정하고 `python scripts/prepare.py --input .moldy-work/brief.json` 실행 승인을 요청하세요. 실행기는 차트의 내장 엑셀과 표시값, 표, 근거, 사진과 배치를 검사합니다. checked가 true인 파일만 안내합니다. 원본이 바뀌거나 검사를 통과하지 못하면 입력을 다시 확인하세요. 기존 슬라이드의 제목을 고칠 때는 해당 슬라이드의 편집 기능을 사용합니다.
