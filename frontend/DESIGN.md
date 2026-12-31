# 몰디 디자인 시스템

새 화면을 만들 때는 이 문서와 실제 호출부를 함께 확인합니다. 아래 명령은 `frontend/`에서 실행합니다.

## 화면을 고르고 시작하기

```sh
bun run ds --list
bun run ds template list
bun run ds ResourcePage
bun run ds --find "빈 화면"
bun run ds --token text
```

`ds`는 [컴포넌트 목록](scripts/design/components.json)의 경로에서 실제 내보내기와 타입을 읽습니다. [화면 예제](scripts/design/examples.tsx)는 제품과 같은 타입 검사를 받습니다. 데이터 조회, 접근 권한, 요청 취소와 저장은 각 기능이 담당합니다.

|틀|먼저 결정할 내용|직접 확인할 동작|
|---|---|---|
|`list`|`ResourcePage`에 제목 한 개, `SearchFilterBar`에 검색과 조건을 둡니다.|처음부터 비어 있으면 만들 수 있는 사용자에게만 만들기 한 개를 표시합니다. 검색 결과가 없을 때는 조건을 지울 수 있어야 합니다. 상세에서 돌아오면 검색어와 초점을 복원합니다.|
|`settings`|독립적으로 저장할 수 있는 값은 `SettingsSectionCard` 단위로 구분합니다.|한 영역을 저장해도 다른 초안이 남아야 합니다. 충돌하면 최신 값과 내 값을 보여 주고 사용자가 선택한 뒤에 다시 보냅니다.|
|`editor`|저장과 위험한 동작을 분리합니다. 입력에는 이름과 오류 설명을 연결합니다.|취소하거나 Esc를 누르면 변경 전 위치로 초점이 돌아오고 입력이 유지돼야 합니다. 전송 중 중복 실행을 막습니다.|
|`chat`|권한과 서버의 실행 상태에 따라 입력과 승인 동작을 정합니다.|재접속과 새로고침 뒤 같은 실행이나 결정을 중복 전송하지 않습니다. 자세한 내용은 아래 채팅 규약을 따릅니다.|
|`wizard`|현재 단계 목록은 한 곳에 둡니다. 이미 결정한 내용은 기록으로 보존합니다.|이전 단계로 갔다가 돌아오거나 다시 열어도 현재 단계와 결정이 일치해야 합니다.|
|`state`|접근 확인 중, 접근 불가, 불러오는 중, 실패, 첫 사용, 조건에 맞는 결과 없음, 정상 상태를 구별합니다.|실패 시 입력을 보존하고 권한이 있을 때만 재시도할 수 있어야 합니다. 데이터가 오기 전에 빈 목록으로 단정하지 않습니다.|

## 목록 화면의 동작과 완료 기준

- 검색어와 필터를 바꾼 뒤에도 Tab과 Shift+Tab으로 행의 상세 링크와 추가 작업 버튼에 닿아야 합니다. Enter로 메뉴를 열고 Esc로 닫으면 그 행의 버튼으로 초점이 돌아옵니다. 대화상자를 열거나 다른 화면으로 이동할 때는 새 대상에 초점을 둡니다.
- 320px에서 검색어를 입력하고 지운 뒤 필터를 조합해 결과가 없는 상태를 만듭니다. 마우스, 터치, 키보드로 각각 초기화합니다. 포인터가 메뉴 항목과 겹칠 때와 벗어날 때 모두 키보드로 열고 닫아 봅니다. 상세에서 돌아오면 검색어, 필터, 페이지와 원래 행의 초점을 복원합니다. 사용자나 조직이 달라지면 이전 상태를 재사용하지 않습니다.
- 스킬 목록에서는 이름, 종류, 상태, 평가, 사용 중인 에이전트 수, 수정일과 행 작업을 두 언어와 두 테마에서 유지합니다. 기존 검색 대상 필드를 유지하고 한글 조합이 끝난 뒤 250ms 동안 추가 입력이 없으면 검색합니다. 종류별 개수에는 검색어와 상태를, 상태별 개수에는 검색어와 종류를 반영합니다. 결과가 없어도 검색창과 필터는 한 곳에 유지합니다.

## 구성과 표시

- 화면에 `main`과 주 제목 `h1`을 하나씩 둡니다. 전역 탐색을 건너뛰고 키보드로 본문에 닿아야 합니다. 목록 자체를 거르는 선택은 `aria-pressed`, 다른 패널을 여는 선택은 연결된 탭과 방향키를 씁니다.
- 화면을 대표하는 동작은 한 개까지만 채운 기본 버튼으로 표시합니다. 별도 디자인을 쓰는 대표 동작에는 `data-primary-action`을 지정합니다. 각 구역의 저장은 `variant="outline"`으로 만들고 버튼에 저장 대상을 씁니다. 선택형 필터에는 `aria-pressed`로 선택 상태를 제공합니다.
- 기존 `components/ui`와 `components/shared`에서 먼저 찾습니다. 아이콘 버튼은 `IconButton`에 동작과 대상을 설명하는 `label`을 넘깁니다. 여러 화면에서 같은 동작이 필요하면 공통으로 옮기고 사용 예와 검사도 함께 추가합니다.
- 새 표는 320px에서도 행별 항목명과 작업을 유지합니다. 긴 이름, 빈 값, 영문, 200% 확대에서 중요 정보나 저장 버튼이 가려지지 않아야 합니다. 제목은 `text-heading`, 일반 본문은 `text-body`, 긴 설명은 `text-prose`, 보조 정보는 `text-caption`을 먼저 검토합니다. 실제 본문은 최소 12px, 한 화면의 본문 글자 크기는 7종 이내로 유지합니다.
- 포인터 조작 영역은 24×24px 이상, 터치에서는 44×44px 이상으로 잡습니다. 키보드 초점과 입력 경계는 인접 배경과 3대 1 이상, 일반 글자는 4.5대 1 이상이어야 합니다. 글자용 강조색 `text-primary-strong-text`와 채운 버튼 위 `text-primary-strong-foreground`를 구별합니다. 색만으로 상태를 알리지 않습니다.
- 한국어 제품 문구는 해요체로 쓰고 영어도 같은 변경에서 검토합니다. ICU 인자명과 형식을 맞춥니다. 입력란에는 무엇을 적으면 되는지 안내합니다. `lint:i18n`은 입력 안내가 비었거나 `Placeholder`, `Search Placeholder`처럼 키를 그대로 읽는 문구를 차단합니다. 사용자가 쓴 이름과 본문은 그대로 둡니다. 등록되지 않은 도구의 내부 인자나 실행 식별자를 표시 이름으로 쓰지 않습니다.
- 승인 기한은 서버의 `expires_at`과 `expiresAt`으로 판단합니다. 만료되면 결정을 막고 최신 상태를 조회합니다. 화면에서 임의로 기한을 정하거나 자동으로 거절하지 않습니다. 기존 요청, 묶음, 다른 탭, 알림과 대화 재개를 함께 확인합니다. 조직 변경과 로그아웃 뒤에는 이전 조직의 요청이나 초안을 노출하지 않습니다.

### 승인 요청의 키보드 동작

- 응답할 수 있는 카드가 나타나도 작성 중인 입력란에서 초점을 옮기지 않습니다. 기본 대화의 입력란 다음에 [승인 요청으로 이동](src/components/chat/approval-navigation.tsx)을 제공합니다. Enter로 같은 대화의 카드에 초점을 옮깁니다. 이 동작은 결정을 보내지 않습니다.
- 카드 안의 순서는 화면과 키보드가 같아야 합니다. 선택할 수 있는 행동만 수정, 거절, 승인 순으로 놓습니다. 거절 사유에서 Esc를 누르면 거절 버튼으로 돌아옵니다. 전송 실패 후 같은 요청이 여전히 유효하면 사유를 보존하고 오류를 알립니다. 권한이나 요청이 바뀌면 이전 입력을 재사용하지 않습니다.
- 묶음 안에서 선택하면 다음 요청의 제목으로 초점을 옮깁니다. 최종 검토에도 각 요청의 대상과 영향을 표시합니다. 받는 대화는 권한과 제목을 확인한 경우에만 표시합니다. 확인할 수 없거나 선택한 뒤 수신처가 바뀌면 일괄 승인과 전송을 막고 다시 확인하도록 안내합니다.
- 결과 안내에는 확인한 결정만 넣고 사유와 원본 인자는 넣지 않습니다. 처리 결과가 비어 있거나 인식할 수 없으면 승인으로 표시하지 않습니다. 여러 건은 선택만으로 전송하지 않고 마지막 확인까지 기다립니다. [키보드 시나리오](e2e/hitl-approval.spec.ts)와 [카드 시험](src/components/chat/tool-ui/__tests__/approval-card.test.tsx)에서 실수로 전송되는 경우가 없는지 확인합니다.

## 새 페이지를 브라우저 검사에 넣기

`src/app`에 접근 가능한 페이지를 만들면 [브라우저 검사 목록](e2e/helpers/design-routes.ts)에 추가합니다. `/reports`라면 `{ route: '/reports', ready: 'table tbody tr, [data-empty-kind="first-use"]' }`로 등록합니다. `ready`에는 조회를 마쳐야 표시되는 본문 요소를 CSS 선택자로 지정합니다. 제목이나 로딩 표시를 지정하면 실제 내용을 검사하기 전에 통과할 수 있습니다. 경로 그룹 괄호는 뺍니다. 동적 경로는 `route`에 `/reports/[id]`처럼 패턴을 쓰고 `prepare(page)`에서 격리된 시험용 데이터를 만든 뒤 그 상세 화면의 상대 주소를 반환합니다. 필요한 권한과 로그인 상태도 그 안에서 준비합니다. 주소는 실제로 검사할 화면을 가리켜야 합니다. 잘못된 주소의 오류 화면만 확인하는 것으로 대신하지 않습니다.

`bun run lint:design-system`은 새 경로 누락, 삭제된 경로, 중복, 비어 있는 `ready`와 동적 경로의 준비 함수 누락을 차단합니다. [기존 경로](scripts/design/existing-routes.json)는 기준 리비전에서 시범 3곳을 뺀 72곳입니다. 이 파일에 새 경로를 추가하지 않습니다. 기존 경로를 시험에 넣을 때는 이 파일에서 해당 행을 빼고 브라우저 검사 목록으로 옮깁니다. PR 기본 검사에서 등록한 경로별로 1440px와 320px를 확인합니다. 전체 화면 시험은 한국어와 영어에서 너비 다섯 가지를 확인합니다. 밝은 모드는 마우스, 어두운 모드는 터치 환경으로 실행합니다. 표에 실제 데이터가 있을 때도 행 선택과 전체 선택이 겹치지 않는지 확인합니다. 대화상자나 탭처럼 별도 주소가 없는 변경은 해당 동작을 여는 기능 시험도 추가합니다.

## 토큰과 검사

1. [공유 원본](../packages/design-tokens/tokens.yaml)은 JSON 문법으로 작성한 YAML입니다. `bun run --cwd ../packages/design-tokens generate`로 `tokens.css`와 `scoped.css`를 함께 만듭니다. 별칭이 가리키는 대상, 밝은 모드와 어두운 모드, 동작 줄이기를 확인합니다. 원본과 생성물을 함께 검토합니다.
2. Office와 웹은 `tokens.css`를 공유합니다. 웹에서만 사용하는 범위는 `scoped.css`와 [system.css](src/app/system.css)에 있습니다. 스킬 목록, 조직 설정, 승인함과 대화 속 승인 카드의 `data-moldy-pilot` 적용 범위를 확인합니다. 포털로 이동하는 메뉴와 대화상자에도 `DesignScope`를 전달합니다. 새 기능 전용 스타일은 해당 폴더의 CSS 모듈에 둡니다.
3. 역할을 추가하면 [등록표](scripts/design/components.json), [화면 틀](scripts/design/templates.json), 예제와 검사 표본을 맞춥니다. `scripts/check-design-system.mjs`의 예외는 파일, 규칙, 사유, 담당, 만료일과 해제 조건을 명시합니다. 만료일을 일괄 연장하거나 경고 기준선을 통째로 갱신하지 않습니다. 고친 항목만 제거합니다.
4. 회귀 시험은 결함이 있을 때 먼저 실패시킵니다. 실제 코드 변경 후 같은 시험과 아래 검사를 실행합니다. PR에서는 구조, 접근성, 양 모드 대비와 세 시범 경로를 검사합니다. 일반 오류와 접근 제한, 빈 목록, 언어 전환, 복귀와 키보드 조작은 기능별 시험에서도 확인합니다.

```sh
bun run preflight
# 로컬 변경 전 기준이 HEAD인 경우입니다. CI에서는 PR의 기준 커밋을 전달합니다.
node scripts/ds.mjs check "$(git rev-parse HEAD)"
bun run lint:all
bun run lint:frontend-architecture:strict
bun x tsc --noEmit
bun run --cwd .. test:related
node scripts/check-design-contrast.mjs
bun run test:e2e:scripted --project=scripted-full --workers=1 e2e/design-baseline.spec.ts
bun run build
bun run --cwd ../office test
bun run --cwd ../office build
```

Chromium과 격리된 테스트 환경을 준비합니다. `e2e/helpers/design-baseline.ts`는 실제 페이지의 글자, 넘침, 조작 영역, 애니메이션과 axe 규칙을 검사합니다. 새 공통 화면은 `e2e/helpers/design-routes.ts`에 경로를 등록합니다. 준비한 경로에 도착하면 본문과 제목이 하나씩 보여야 합니다. 새 동작은 별도 시나리오에서 시험합니다. 한국어와 영어, 밝은 모드와 어두운 모드, 320·390·768·1024·1440px에서 전후 화면을 비교합니다. 자동 검사 결과와 사용자 관찰 결과는 구분해 기록합니다.

---

# Moldy Chat Design Contract

## Baseline

이 문서는 assistant-ui 0.15 마이그레이션 시 유지해야 하는 현재 Moldy 채팅의
소스 기준선이다. 외부 제품이나 Aside UI를 관찰해 복제한 기준선이 아니다.

- `@assistant-ui/react`는 메시지·컴포저·도구 렌더링 표면을 담당한다.
- 기존 Moldy SSE와 LangGraph v3 BFF가 실행 상태의 기준이다. UI 라이브러리
  업데이트가 전송 프로토콜이나 체크포인트 수명주기를 바꾸지 않는다.
- 기본 대화, Builder, Assistant Panel은 같은 메시지 프리미티브를 공유하지만
  각 표면의 도구 및 HITL 정책은 유지한다.

## Layout and surfaces

- 스레드는 세로 전체 높이를 사용하며, 스크롤 가능한 transcript와 하단 고정
  composer를 분리한다.
- 일반 transcript 폭은 `max-w-3xl`, Builder transcript 폭은 `max-w-4xl`이다.
- 사용자 메시지는 오른쪽 정렬된 primary bubble과 사용자 avatar를 사용한다.
  어시스턴트 메시지는 왼쪽 avatar 뒤의 평면 content column으로 렌더한다.
- artifact와 subagent 상세는 기존 right rail에서 연다. 모바일 artifact layer와
  rail 너비/resize 동작은 별도 Moldy surface 계약으로 유지한다.
- surface, radius, shadow, status는 `moldy-*` 클래스와 semantic token을 사용한다.
- `DialogShell`은 지정된 크기와 관계없이 viewport 좌우 1rem gutter 안에 머물러야
  한다. 두 열 선택기는 1024px 미만에서 한 열로 전환하고, 현재 선택 목록의 높이를
  제한해 다음 탐색 영역과 닫기 동작을 같은 스크롤 흐름에서 사용할 수 있어야 한다.
- 한국어 설명 문구는 단어 내부의 마지막 음절이 고립되지 않도록 `break-keep`과
  균형 잡힌 wrapping을 사용한다. URL, 이메일, 사용자 입력처럼 긴 비분절 값은
  별도의 `break-words` 또는 가로 스크롤 경계를 둔다.
- 설정 사이드바의 navigation 영역과 하단 utility footer는 서로 겹치지 않는다.
  메뉴가 늘어나면 navigation 스크롤을 유지하고 마지막 항목이 footer 경계에서
  부분적으로 잘리지 않도록 그룹 밀도와 하단 경계를 함께 검증한다.

## Interaction contract

- 반복 탐색 앞에는 키보드로 초점 가능한 본문 건너뛰기 링크를 두고, 앱 셸의
  `main` landmark는 페이지당 하나만 유지한다.
- `primary-strong` 배경 위 텍스트는 테마별 `primary-strong-foreground` 토큰을
  사용하며, 작은 상태 배지와 사이드바 캡션도 WCAG AA 명도 대비를 만족해야 한다.
- Enter는 전송, Shift+Enter는 줄바꿈이며 한국어 IME 조합 중에는 전송하지 않는다.
- 실행 중에는 Stop이 현재 run 취소 경로를 사용한다. 실패 메시지는 transcript에
  남고 재시도 affordance를 제공한다.
- 첨부는 composer와 메시지에 유지되며 paste/add-attachment capability를 존중한다.
- 편집, 재생성, branch picker, copy, feedback, token usage, timestamp 동작을
  메시지 metadata와 함께 유지한다.
- streaming loading, tool state, HITL decision, subagent progress, artifact cards,
  reconnect indicator, memory/compaction 표시는 서버 이벤트를 기준으로 유지한다.
- `ask_user`와 HITL 승인은 같은 pending-interaction 카드 문법(상태 헤더, 본문,
  하단 action)을 사용한다. 복수 결정은 카드를 세로로 쌓지 않고 한 번에 한 단계만
  보여주며, 마지막 단계에서 기존 LangGraph `Decision[]` 계약으로 한 번 재개한다.
- pending-interaction 카드는 정상적인 사용자 판단 단계이므로 `bg-card` 중립 표면을
  사용한다. 위험·오류를 뜻하는 전체 경고색 배경은 사용하지 않고, 상태 구분은
  헤더 아이콘과 실제 승인·거절 action 색상으로 제한한다.
- 실행 중 메시지는 기본적으로 서버 대기열에 저장한다. Steer는 `대기 → 즉시 전송
준비 → 전송 중`의 명시적 상태 전이를 사용하며, 첫 클릭은 로컬 확인 상태만 바꾸고
  `지금 보내기`를 누른 두 번째 클릭에서만 현재 run 취소와 우선 실행을 요청한다.
  편집, 순서 변경, 삭제는 항목별 보조 메뉴로 유지한다.
- 현재 Todo는 모델이 보낸 순서를 유지해 작업 흐름을 왜곡하지 않는다. 상단 계획은
  접힌 상태에서도 완료 수와 현재 진행 항목을 요약하고, transcript의 과거
  `write_todos` 호출은 기본적으로 접어 현재 계획과의 시각적 경쟁을 줄인다.
- transcript가 바닥에서 벗어나면 scroll-to-bottom control을 노출하고, 검색은
  현재 viewport가 보이는 경우에만 Cmd/Ctrl+F로 연다.

## assistant-ui 0.15 compatibility

- scope action은 `useAui()`의 property accessor(`aui.thread`, `aui.composer`,
  `aui.message`)를 사용한다. scope가 선택 사항이면 `aui.optional.<scope>`로
  availability를 확인한다.
- 상태 구독은 `useAuiState`를 사용한다. 제거된 legacy runtime/context hook은
  사용하지 않는다.
- LangChain 메시지 변환기는 0.0.29의 단일-message 반환 계약을 따르면서 Moldy의
  usage, branch, terminal notice, `moldy_ui` data part metadata를 보존한다.
- tool renderer는 `defineToolkit` 도메인 registry로 선언하고 각 runtime
  provider에 `AuiConfig({ tools: Tools({ toolkit }) })`로 주입한다. renderer는
  backend가 실행한 tool call을 표시만 하며 client executor를 추가하지 않는다.
- main chat과 Assistant Panel은 approval을 포함한 `ALL_TOOLKIT`, settings 테스트
  chat은 paused-run HITL만 뺀 `SETTINGS_TEST_TOOLKIT`, Builder는 전용
  `BUILDER_TOOLKIT`을 사용한다.
- 등록되지 않은 tool은 grouped-parts fallback이 담당하고, search-shaped 결과의
  rich rendering을 유지한다. `DataUI`는 기존 `AssistantThread` 등록 경로를
  그대로 사용한다.

## Selected text and side chat

- Codex 참조 이미지의 세 가지 동작(채팅에 추가 / 더 자세히 / 사이드 채팅에
  질문하기)을 흰색 선택 메뉴로 제공한다. 도구 출력이나 버튼 텍스트는 선택 대상에서
  제외하고, 하나의 메시지 본문 안에서 선택한 텍스트만 인용한다.
- 인용 칩은 원문, 출처 대화, 선택한 메시지, 사용자 댓글을 구분한다. 호버·초점으로
  미리보기, 클릭으로 댓글 편집·원문 이동, 개별 제거를 지원한다. 원문은 수정하지 않는다.
- 본 채팅과 사이드 채팅은 같은 에이전트를 사용하되 대화 ID, 실행, 입력 초안,
  대기열과 런타임 상태를 분리한다. 전달은 명시적으로 선택한 인용만 사용하며 전체
  대화를 자동 복제하지 않는다. 기존 설정용 Assistant나 파일 뷰어는 대체하지 않는다.
- 사이드 대화는 서버에 저장하지만 일반 목록에는 자동 노출하지 않는다. 패널 닫기는
  삭제가 아니며, 명시적 저장 동작으로 일반 대화로 전환한다. 임시·자동 삭제라고
  표시하지 않는다. 모바일은 단일 포커스 dialog, 데스크톱은 오른쪽 분할 패널이다.
- 부모-사이드 연결은 DB에 저장하여 새로고침 뒤에도 같은 대화를 연다. 부모 삭제 시
  숨겨진 사이드 기록은 일반 목록에 보존한다. M77 마이그레이션이 필요하다.
- base-ui anchored popover의 collision/focus/escape 동작을 사용한다. beui tooltip의
  호버·초점·터치 접근성 원칙을 참고하되 추가 모션 라이브러리는 설치하지 않는다.
  색상 전환은 기존 150ms 토큰을 사용하고 reduced-motion에서는 움직임을 제거한다.

## MCP Apps policy

- MCP Apps의 resource 읽기와 tool 호출은 대화·run·tool-call에 결합된 서버 proxy만
  사용한다. 브라우저의 URI, server ID, binding ID, URL, credential은 권한 근거가
  아니다.
- app iframe은 추가 form, popup, download 권한 없이 격리하고, resource CSP는
  기본 거부 후 서버가 검증한 HTTPS origin만 허용한다.
- 일반 링크 열기와 대화 메시지 전송은 Moldy host policy에서 항상 오류로 거부한다.
  `@assistant-ui/react` 0.15.18의 공개 API는 handler를 생략하면 각각
  `window.open`과 thread append 기본값을 활성화하고, 거부 handler를 주면
  initialize 응답에 capability를 표시한다. 따라서 현재는 명시적인 거부 handler로
  side effect를 차단하며, widget에 action이 보인 뒤 policy error가 반환될 수 있는
  SDK 호환성 debt를 수용한다. 비공개 protocol shim이나 package patch는 사용하지
  않는다.
