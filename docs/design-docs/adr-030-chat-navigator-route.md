# ADR-030 채팅 URL을 바꿀 때 사이드바 선택 유지

상태: 적용됨

새 대화를 첫 메시지로 저장하면 채팅 화면을 다시 마운트하지 않고 URL을 실제 대화 주소로 바꾼다. Next.js의 `usePathname()`에는 잠시 이전 주소가 남아 사이드바가 새 대화를 선택할 수 없다.

사이드바는 경로 교체 이벤트의 주소를 임시로 쓰고, 라우터가 같은 주소를 반환하는 렌더에서 임시값을 지운다. 이렇게 하면 주소 일치를 확인한 뒤 상태를 비우기 위해 effect와 추가 렌더를 기다릴 필요가 없다. [채팅 탐색 회귀 테스트](../../frontend/tests/components/layout/chat-navigator.test.tsx)

이전 주소에서 복사한 탐색 상태가 뒤로 가기에 남지 않도록 새 주소로 승격할 때는 `window.history.replaceState(null, '', path)`를 호출한다. 인스턴스의 메서드를 거쳐야 Next.js도 주소 교체를 관찰한다. [뒤로 가기 회귀 테스트](../../frontend/src/lib/chat/__tests__/chat-route-replacement.test.ts)

## 사이드바 목록의 조회와 즉시 반영

에이전트 그룹을 열 때 첫 페이지를 조회하고, ‘더 보기’는 이미 받은 행부터 보여 준다. 서버의 다음 페이지는 그 뒤에 요청해 접혀 있는 목록의 초기 비용을 줄인다. 최근 활동은 목록이 제공하는 마지막 대화 시각을 우선하고, 그 값이 없을 때 에이전트 수정 시각을 사용한다.

새 대화는 상세 응답을 받는 즉시 목록에 추가한다. 성공 직후 같은 목록을 다시 읽는 비용은 줄이고 실행이 끝날 때 서버와 맞춘다. 상세 조회에 실패하면 목록을 바로 다시 읽는다. 실행 중 표시는 서버의 `active_run`을 기준으로 하며, 현재 탭에서 막 시작한 스트림만 다음 조회 전에 먼저 표시한다. [사이드바 페이지 조회](../../frontend/e2e/chat-navigator-live.spec.ts) · [새 대화 반영](../../frontend/src/app/agents/%5BagentId%5D/conversations/%5BconversationId%5D/page.tsx) · [실행 표시](../../frontend/src/components/layout/chat-navigator-session-row.tsx)

## 탐색 캐시의 수명과 제목 열람

공통 조회 클라이언트는 로그인 화면과 일반 화면의 분기 위에 두어 경로만 바뀌었을 때 진행 중인 읽기와 캐시를 유지한다. 대화 이력을 가려야 할 때는 상세·목록·검색 캐시에 남은 제목도 비운다. 그동안 도착한 조회 응답이나 새 대화 추가가 제목을 되살릴 수 있어 해당 캐시의 후속 변경도 확인한다. [앱 레이아웃](../../frontend/src/components/layout/app-layout.tsx) · [대화 제목 처리](../../frontend/src/lib/hooks/use-conversation-title.ts)

## 딥링크로 연 MCP 서버 상세 화면

MCP 서버 상세 화면은 처음에 URL이 가리키는 카드를 연다. 사용자가 다른 카드를 열거나 닫으면 그 선택을 우선하고 URL도 맞춘다. 닫는 동안 이전 카드가 다시 열리거나 새로고침 뒤 처음 카드로 돌아가는 일을 막기 위해서다. [MCP 서버 상세 선택](../../frontend/src/app/mcp-servers/_components/mcp-servers-page-client.tsx)

## 목록에서 제외하는 빌더 내부 에이전트

스킬 빌더는 사용자별 내부 에이전트 행으로 실행한다. 일반 에이전트 목록과 직접 편집·삭제 경로는 일반 실행 프로필만 대상으로 삼아 빌더의 실행 기반이 독립적인 사용자 에이전트처럼 노출되거나 변경되지 않게 한다. [목록 조회](../../backend/app/services/agent_query_service.py) · [에이전트 접근 검사](../../backend/app/routers/agents.py)
