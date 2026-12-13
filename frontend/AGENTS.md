<!-- BEGIN:nextjs-agent-rules -->

## This is NOT the Next.js you know

This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` (resolved from this file's directory; in monorepos the `next` package may not be visible from the repo root) before writing any code. Heed deprecation notices.

This block is written and re-added by `next dev` — verify at `node_modules/next/dist/server/lib/generate-agent-files.js`. Removing it from a diff only re-creates the uncommitted change; committing it with your work keeps the tree clean.

<!-- END:nextjs-agent-rules -->

<!-- BEGIN:nextjs-agent-upgrade -->

## Next.js upgrade reminders

Upgrade reminders emitted by this project's installed Next.js CLI during `next dev` or `next build` are part of the `experimental.agentUpgrade` workflow. Follow these reminders' instructions while respecting user instructions declining upgrades.

<!-- END:nextjs-agent-upgrade -->

## 몰디 화면을 추가하거나 고칠 때

1. DESIGN.md와 바꿀 경로를 읽고 이 폴더에서 `bun run ds --list`, `bun run ds template list`, `bun run ds --find "빈 화면"`, `bun run ds --token text`로 기존 화면과 컴포넌트, 적용 범위를 찾습니다. 이름으로 조회하면 실제 import와 사용 조건이 나옵니다.
2. ui와 shared를 재사용합니다. 임의 색과 크기, 새 전역 클래스, 브라우저 confirm, title만 있는 아이콘 버튼을 추가하지 않습니다. 새 기본값은 두 앱에 미치는 영향을 검증합니다.
3. 정상, 빈 값, 대기, 권한, 실패, 복귀를 두 언어와 두 테마, 키보드와 모바일에서 확인합니다. 저장 형식, 권한, 마스킹, 재개 동작을 바꾸기 전에는 기존 데이터와 다른 경로의 호환 시험을 추가합니다.
4. 새 페이지를 `e2e/helpers/design-routes.ts`에 등록합니다. `ready`에 목록의 첫 행이나 첫 사용 안내처럼 조회가 끝나야 보이는 본문 요소를 지정합니다. 동적 경로는 격리된 데이터로 실제 주소를 준비합니다. 주소가 없는 UI는 동작 시험으로 확인합니다.
5. 결함을 재현해 회귀 시험의 실패와 수정 후 성공을 확인합니다. `bun run lint:design-system`과 해당 테스트를 실행합니다. 예외에는 이유와 만료 조건을 남기고 실제로 실행한 결과만 기록합니다.
