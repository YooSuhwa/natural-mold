# Contributing to Moldy

Moldy는 정식 출시를 앞두고 개발 중인 오픈소스 AI 에이전트 빌더입니다. 기여를 환영합니다.

## 시작하기

전체 세팅은 루트 [`README.md`](./README.md) / [`README_KO.md`](./README_KO.md) +
백엔드 [`backend/README.md`](./backend/README.md) 참조.

```bash
# 런타임: Python 3.12 → uv가 자동 설치 · Node 26.15.1 → 직접 설치 (.node-version = 26.15.1)

# DB
docker-compose up -d postgres

# Backend
cd backend && uv sync && uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8001

# Frontend
cd frontend && bun install && bun run dev
```

## 브랜치 / 커밋 규칙

- main 직접 커밋 금지 — 기능은 `feature/{이름}`, 버그는 `fix/{이슈}`, 청소는 `chore/{대상}` 브랜치에서 작업 후 PR 머지
- 커밋 메시지와 PR은 영어로 쓴다. 형식은 [AGENTS.md의 커밋과 PR](AGENTS.md#커밋과-pr)에 있고, [커밋 훅](.husky/commit-msg)과 PR의 `pr-format` 체크가 검사한다.
- 본문은 변경 의도(WHY) 위주. 무엇을 했는지(WHAT)는 diff에서 보이므로 핵심만
- 커밋 끝에 `Co-Authored-By: Claude <noreply@anthropic.com>` 권장 (Claude Code 사용 시)

## 코드 컨벤션

백엔드 타입과 린트 설정은 [pyproject.toml](backend/pyproject.toml), 프론트엔드 검사 명령은 [package.json](frontend/package.json)에 있다. 화면의 디자인 결정 배경은 [ADR-010](docs/design-docs/ADR-010-ui-tokens-and-dialog-shell.md)을 참고한다.

## PR 체크리스트

- [ ] 저장소 루트에서 `bun run check` 통과 (정적 검사와 목록 검사, 2~4분)
- [ ] PR 본문을 [템플릿](.github/pull_request_template.md)에 맞춰 영어로 작성, 화면이 바뀌었으면 이미지나 영상 첨부
- [ ] 관련 이슈 번호 연결 (있을 경우)

개발하는 동안에는 `bun run test:related`로 고친 파일과 관련된 테스트만 돌린다. 전체 테스트는 PR에 push할 때마다 CI가 돌리므로, 리뷰와 수정을 마친 뒤 PR을 열고 고칠 것은 모아서 한 번에 push한다. 소스 파일이나 API 경로 전체를 훑는 테스트를 새로 쓰면 [guards.txt](backend/tests/guards.txt)에 이름을 더한다.

CI가 실패하면 `scripts/ci-failures.sh PR번호`로 이유를 본다. 끝난 잡의 실패부터 보여 주므로 나머지 잡이 도는 동안 고치기 시작할 수 있다. push는 나머지 결과까지 확인한 뒤 한 번만 한다.

PR은 `bash scripts/merge-when-green.sh PR번호`로 병합한다. 마지막 커밋에서 필수 체크가 모두 통과했을 때만 병합하고, 그렇지 않으면 통과하지 않은 체크와 주소를 보여 준다.

첫 CI 통과율과 CI에 걸린 시간은 `python3 scripts/ci_flake_report.py`로 본다.

## 보안 이슈

보안 취약점은 공개 Issue로 보고하지 마시고 [`SECURITY.md`](./SECURITY.md)의 절차를 따라주세요.

## 라이선스

기여하신 내용은 MIT 라이선스로 배포됩니다 (`LICENSE` 참조).
