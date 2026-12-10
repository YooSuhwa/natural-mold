---
name: delete-comment
description: 코드 주석을 감사·정리할 때 사용한다. 중복·낡은 설명을 지우고, 편법은 이슈로, 설계 근거는 ADR로 옮긴다.
---

저장소 루트에서 정리 전후에 같은 범위를 스캔한다. 경로를 생략하면 저장소 전체를 조사한다.

```sh
uv run --no-project --python 3.12 --with-requirements scripts/comment_audit/requirements.txt python scripts/comment_audit/scan.py [경로 ...]
```

`protected`가 표시된 주석은 도구 지시나 라이선스 고지 등 보존 사유를 확인한다. 나머지는 주변 구현·호출부·테스트와 대조해 각각 분류한다.
‘삭제 금지’라고 적힌 제약은 해당 심볼과 호출부까지 추적하고, 독립 검토자가 변경분에서 누락된 린트·타입 검사 억제 지시와 삭제 근거를 확인한다. [Cursor 원문](https://github.com/cursor/plugins/blob/main/pstack/skills/no-comments/SKILL.md)

| 분류 | 처리 |
|---|---|
| Tautology | 이름·타입·분기·테스트에서 그대로 읽히는 설명을 삭제한다. |
| Stale | 지금과 다른 동작·경로·전제를 소스나 이력으로 확인하고 삭제한다. |
| Excuse | 편법이 남은 위치와 영향, 수정 완료 조건으로 GitHub 이슈를 등록하거나 같은 문제의 기존 이슈를 찾은 뒤 주석을 삭제한다. |
| Decision Record | `docs/design-docs/adr-*.md`에서 해당 결정을 찾아 빠진 제약·선택 이유·결과를 보완한다. 새 결정이면 ADR을 작성하고 주석을 삭제한다. |

이번에 검토한 주석과 남은 주석을 구분해 보고한다. 이슈와 ADR을 연결하고, 예상 절감 줄 수는 주석만 있는 물리적 줄을 중복 없이 센다. 코드 끝에 붙은 주석은 지워도 그 줄이 남는다. 영향받는 테스트와 `bun run lint:comments`를 실행한다. 커밋된 변경까지 포함하려면 `bun run lint:comments --base <기준 커밋>`을 쓴다.
