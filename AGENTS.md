- 제품 문구는 사용자가 이해하기 쉬운 자연스러운 한국어로 쓴다.
- SDK나 기존 API의 내부 구현을 바꿀 때는 호출부와 저장된 작업의 재개 동작을 확인한 뒤 호환성 기대값을 고친다.
- 권한·승인·마스킹 경계가 바뀌면 같은 데이터를 다루는 다른 경로와 기존 데이터에 미칠 영향도 검토한다. 기능을 삭제할 때는 동적으로 불리는 모듈과 번역 키도 살핀다.
- 회귀 테스트의 기대값은 사용자에게 약속한 동작에서 정한다. 잡으려는 결함을 되살려 실패를 확인하고, 실모델 평가에서 달라진 결과는 사례별로 검토한다.

## 로컬 개발 서버 (macOS·Linux)

- 새 세션에서는 `git rev-parse --show-toplevel`과 `git status -sb`로 작업할 워크트리와 브랜치를 확인한다.
- 처음 준비할 때는 [README_KO.md의 로컬 개발 절차](README_KO.md#로컬-개발)를 따른다. 추가 워크트리에서는 `bash scripts/worktree-setup.sh`로 기본 체크아웃의 환경과 데이터를 연결하고 루트에서 `bun install --frozen-lockfile`을 실행한다. 같은 DB를 쓰는 워크트리는 데이터와 작업 큐를 공유한다.
- 루트에서 `bun run dev:status`로 현재 워크트리의 경로, 상태, HTTPS 주소를 확인한다. `ready`이면 해당 주소를 재사용한다. `starting`이나 `stopping`이면 작업이 끝날 때까지 기다린다. `unhealthy`이면 실행 터미널의 로그와 프록시를 확인한다. `ready`일 때만 종료 코드가 0이다.
- 전체 앱은 저장소 루트에서 `bun run dev`로 실행한다. Portless가 HTTPS 주소와 포트를 배정하고 웹, Office, API, 워커 두 개가 함께 뜬다. `frontend/`에서 실행하면 Next.js만 뜬다.
- 터미널의 `Moldy ready`에 표시된 주소를 사용한다. 브랜치 끝 이름이 겹치면 `PORTLESS_PREFIX=chat-review bun run dev`처럼 고유한 이름을 지정한다. 다른 워크트리의 주소를 `--force`로 인수하지 않는다. 다른 세션에서 상태 확인과 종료를 할 때는 접두사를 다시 지정할 필요가 없다.
- 종료할 때는 같은 워크트리 루트에서 `bun run dev:stop`을 실행하거나 원래 터미널에서 Ctrl+C를 누른다. 다른 워크트리와 공용 Portless 프록시는 계속 실행된다.
- Next.js 코드를 수정하기 전에는 `frontend/node_modules/next/dist/docs/`에서 설치된 버전의 해당 가이드를 읽는다.

## 로컬 E2E와 브라우저 검증

- [E2E 가이드](docs/e2e-coverage.md)의 격리 실행기와 [verify-moldy](.agents/skills/verify-moldy/SKILL.md)는 각자 전용 Portless HTTPS 주소를 만든다. 실행 중인 개발 서버 주소를 재사용하지 않는다.
- 스킬은 `up.sh`가 출력한 실행 ID로 `doctor.sh`, `drive.mjs --run`, `down.sh`를 실행한다. 개발 서버와 공용 프록시는 그대로 둔다.
