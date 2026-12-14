## ADR-006: assistant-ui ExternalStoreRuntime 어댑터

## 2026-11-28 보충 지시와 개인 내보내기

일반 채팅에서 ‘지금 반영’으로 보낸 보충 지시는 다음 모델 호출 전에 현재 실행에 전달된다. 승인 대기 중에는 해당 실행과 승인 요청에 묶어 보관한다. 보충 말풍선은 실시간 화면, 새로고침, 공유와 내보내기에서 같은 위치에 표시된다. 같은 실행에 전달할 수 없을 때는 사용자가 확인한 뒤 중단 후 새 실행을 시작한다.

개인 Markdown·JSON 다운로드는 클릭할 때 `GET /api/conversations/{id}/messages?view=export`로 소유권과 선택한 분기를 다시 확인한다. 진행 중인 실행이 끝나면 서버가 차단 이력을 적용한 대화 사본을 내려준다. 브라우저는 이 응답을 Markdown 또는 JSON으로 변환하고, 번역한 표시 이름과 기계가 다시 읽을 수 있는 ISO 시각을 사용한다. [다운로드 시점의 조회](../../frontend/src/components/chat/export-dialog.tsx) · [파일 형식 변환](../../frontend/src/lib/chat/conversation-export.ts)

## 선택한 스레드에서 본문 검색

현재 대화의 검색은 선택된 스레드에 렌더된 메시지 본문에서만 찾는다. 버튼·스크린리더 전용 레이블·메시지 메타데이터를 제외해 검색 결과를 누르면 사용자가 화면에서 읽을 수 있는 본문으로 이동한다. [메시지 검색과 이동 대상](../../frontend/src/lib/chat/chat-search.ts)

> **2026-09-07 현재 구현 부록.** 아래 2026-06-13 결정 기록은 당시의 맥락·대안·legacy 경로를 보존한다. 이 부록은 현재 main v3 표면의 동작만 교정하며, AG-UI 전환이나 viewer 교체를 결정하지 않는다.

## 2026-09-07 현재 구현 부록

### 런타임과 공식 UI 표면

- main `langgraph_v3`는 `useMoldyLangGraphStream`이 Moldy의 conversation-scoped LangGraph stream과 raw state/activity를 소유하고, 결과를 assistant-ui `useExternalStoreRuntime`으로 bridge한다. primary transport는 이 custom LangGraph 경로이며, `@assistant-ui/react-langchain` full runtime hook이나 AG-UI를 primary로 마운트하지 않는다.
- `AssistantPanel`과 conversational Builder는 legacy `useChatRuntime`을 유지한다. 모든 채팅 표면이 한 hook을 공유한다고 가정하지 않는다.
- 현재 공개 assistant-ui API는 `AuiConfig`, `Tools`, `defineToolkit`, `useAui`, `useAuiState`를 사용한다. main chat/AssistantPanel은 HITL을 포함한 `ALL_TOOLKIT`, settings TestChatPanel은 `SETTINGS_TEST_TOOLKIT`, Builder는 `BUILDER_TOOLKIT`을 사용한다.
- 해석된 주요 버전은 `@assistant-ui/react` 0.15.18, assistant-ui core 0.3.17, `@langchain/react` 1.0.35이다. lockfile에서 직접 `@langchain/langgraph-sdk`는 1.9.22이고 React 의존성 아래 중첩 SDK는 1.10.2이므로 둘을 하나의 버전으로 평탄화하지 않는다.

### 현재 대화 계약과 한계

- 일반 입력은 durable queue input으로 접수되고, 서버 claim 뒤에만 active run이 생긴다. `run_id` 없는 accepted pending input은 실패가 아니다.
- Steer는 우선 정정 입력을 durable하게 접수하고 predecessor 취소를 요청·확인한 뒤 committed state에서 **새 run**을 시작한다. same-run Steer는 현재 run을 보존한 채 다음 agent step에서 새 지시를 소비하는 별도 계약이며 구현하지 않았다. 이는 실행 중인 provider request의 token을 수정·주입하는 것과도 다르다. checkpoint에 아직 반영되지 않은 외부 tool effect에는 범용 exactly-once 보장이 없다.
- 실패 retry는 정확한 failed durable input을 새 client request ID로 재접수하고, 불확실한 응답은 같은 request ID로 한 번 reconcile한다. 성공 turn regenerate나 checkpoint fork가 아니다.
- slash command는 실제 capability만 연다. `/search`는 rendered transcript 검색, `/export`는 로드된 envelope의 Markdown/JSON export이며 backend full-history/PDF export가 아니다. `/compact`는 인증된 수동 action이 없어 disabled다. 알 수 없거나 불가한 command를 모델에 조용히 보내지 않는다.
- `@file`, `@artifact`, `@skill`, `@conversation`은 multimodal model input이 아니라 authorize 후 고정한 text snapshot이다. 최대 8개, 각 UTF-8 32 KiB, 합계 128 KiB이며, dispatch 때 권한을 다시 확인하되 새 콘텐츠로 snapshot을 교체하지 않는다. label은 표시용이다.
- terminal metrics는 nullable replay-safe snapshot이다. 누락된 capture는 0이 아니라 `unknown`/`null`이며 root/descendant tool·subagent count와 inclusive total을 구분한다. activity가 잘리면 `activity_truncated`으로 알리고, usage 없는 text-only response는 elapsed time만 있고 activity/token이 비어 있을 수 있다.
- MCP App은 conversation/run/tool/server provenance로 범위가 정해진 backend proxy와 sandbox renderer를 사용한다. metadata는 권한을 부여하지 않고 browser credential은 노출하지 않는다. 공식 renderer가 capability를 표시할 수 있어도 Moldy는 `openLink`와 `sendMessage`를 명시적으로 deny하며, widget은 보이는 action에 policy error를 받을 수 있다.
- side chat은 같은 user/agent의 app-shell에서 close/reopen과 same-tab navigation 동안만 유지되고 user 전환 시 초기화된다. reload/cross-device persistence나 main conversation을 side transcript 저장소로 쓰는 동작은 제공하지 않는다. pinned summary는 user-selected display snapshot일 뿐 memory/prompt injection/automatic summary가 아니다. dictation은 editable composer에서 browser `SpeechRecognition` adapter를 사용하며, 별도 transcription backend나 credential flow는 없다. QA는 speech double을 사용하고 실제 microphone end-to-end는 검증하지 않았다.

### 구현 및 검증 경로

주요 구현 앵커는 `frontend/src/lib/chat/langgraph-runtime/use-moldy-langgraph-stream.ts`, `frontend/src/components/chat/chat-runtime-section.tsx`, `frontend/src/lib/chat/tool-ui-registry.ts`, `backend/app/services/conversation_run_worker.py`, `backend/app/services/chat_resource_context.py`, `frontend/src/lib/chat/mcp-apps/renderer.tsx`, `frontend/src/components/agent/assistant-side-chat-provider.tsx`이다.

기능별 scripted-capture catalog는 `frontend/e2e/chat-message-queue.spec.ts`, `chat-commands-context.spec.ts`, `chat-run-summary.spec.ts`, `chat-mcp-apps.spec.ts`, `chat-recovery-discovery.spec.ts`, `chat-dictation.spec.ts`이다. 전체 suite 대신 다음처럼 하나의 catalog spec만 실행한다.

```sh
# Select Node 22 with the local toolchain manager first; node --version must print v22.x.
node --version
cd "$(git rev-parse --show-toplevel)"
manifest=".omo/evidence/project-restart-consolidated-roadmap/chat-recovery-discovery-$(date -u +%Y%m%dT%H%M%SZ).json"
NEXT_PUBLIC_CHAT_RUNTIME=langgraph_v3 E2E_TEST_HELPERS_ENABLED=true RATE_LIMIT_ENABLED=false E2E_CAPTURE_TOUR=1 \
  bash scripts/run-isolated-e2e-tests.sh scripted --project scripted-capture \
  --manifest "$manifest" \
  -- e2e/chat-recovery-discovery.spec.ts --workers=1 --retries=0
```

### 상태: 승인됨, 2026-06-13 LangGraph v3 확장 승인

### 맥락
- 3곳(대화, 생성, AssistantPanel)의 채팅 UI를 assistant-ui 라이브러리로 통합
- 기존 백엔드 SSE API는 변경 없이 유지해야 함
- 기존 코드: Jotai atoms(streamingMessageAtom 등) + 직접 SSE 소비 패턴

### 결정
**useExternalStoreRuntime + useExternalMessageConverter** 조합 사용

1. **convert-message.ts**: `useExternalMessageConverter.Callback<Message>` 콜백
   - user → `{ role: 'user', content: string }`
   - assistant → `{ role: 'assistant', content: [text, ...tool-calls] }`
   - tool → `{ role: 'tool', toolCallId, result }` (자동 병합)

2. **use-chat-runtime.ts**: `useExternalStoreRuntime` 기반 어댑터 훅
   - TanStack Query messages + 스트리밍 중 optimistic messages 병합
   - `useExternalMessageConverter`로 ThreadMessage[] 변환
   - `onNew`: SSE AsyncGenerator 소비, 스트리밍 상태 축적
   - `onCancel`: AbortController로 스트림 취소

### 대안
- **옵션 A**: ExternalStoreAdapter.convertMessage (per-message)
  - 장점: 단순
  - 단점: tool 메시지 병합 불가 (per-message 스코프)
- **옵션 B (선택)**: useExternalMessageConverter (batch)
  - 장점: tool 메시지를 tool-call에 자동 병합, WeakMap 기반 캐싱
  - 단점: 추가 훅 호출
- **옵션 C**: 커스텀 RuntimeCore 직접 구현
  - 장점: 완전한 제어
  - 단점: 과도한 복잡도, assistant-ui 내부 API 의존

### 결과
- 기존 SSE 인프라(stream-chat.ts, stream-assistant.ts) 그대로 재사용
- Jotai atoms(streamingMessageAtom 등)은 점진적 제거 가능
- 대화/AssistantPanel 모두 동일한 useChatRuntime 훅으로 통합

### 2026-06-13 확장 결정: LangGraph v3 런타임

기존 `useExternalStoreRuntime` 결정은 legacy Moldy SSE 경로에 유지한다. 다만 DeepAgents/LangGraph v3 스트리밍을 제대로 표현하기 위해 채팅 런타임에 feature-flagged LangGraph v3 경로를 추가한다.

결정:

- `NEXT_PUBLIC_CHAT_RUNTIME=langgraph_v3`일 때 프론트는 `@langchain/react` `useStream`을 1개만 생성한다.
- 이 stream은 Moldy BFF의 conversation-scoped Agent Streaming Protocol endpoint를 사용한다.
- assistant-ui는 계속 채팅 표면을 담당하지만, 의미론적 source of truth는 LangGraph stream이다.
- `useMoldyLangGraphStream`은 root coordinator messages를 assistant-ui `useExternalStoreRuntime`으로 변환하고, raw stream은 DeepAgents state/subagent selector에 그대로 노출한다.
- HITL resume은 assistant-ui tool UI에서 decision을 모은 뒤 `stream.respond` / BFF `input.respond` / LangGraph `Command(resume=...)`로 처리한다.
- approval 이후 SDK thread lifecycle subscription이 terminal 상태에 갇히지 않도록, resume 직후 public `getThread().subscribe('lifecycle', ...)` 경로로 thread stream을 재동기화한다.
- lifecycle/input subscription은 run 단위가 아니라 thread 단위로 유지한다. BFF는 저장 이벤트 replay, 최신 live broker follow, broker rotation, idle replay throttling을 처리한다.

비결정:

- `@assistant-ui/react-langchain`의 full runtime hook을 primary로 마운트하지 않는다. Moldy가 raw `@langchain/react` stream을 직접 소유해야 subagent selector, artifacts, memory, usage, branch/replay 상태를 한 stream에서 공유할 수 있다.
- `@assistant-ui/react-langgraph`는 참고 구현/utility source로 유지하되 primary runtime으로 채택하지 않는다. 해당 adapter는 generic LangGraph assistant-ui 동작에는 적합하지만, Moldy의 root coordinator transcript와 scoped subagent transcript 분리 요구에는 직접 맞지 않는다.
- AG-UI는 외부 호환 프로토콜로 유지 가능하지만, Moldy 내부 primary runtime으로 LangGraph v3 이벤트를 AG-UI로 먼저 평탄화하지 않는다.

검증 기준:

- 단위 테스트는 `useMoldyLangGraphStream`이 한 stream만 만들고 assistant-ui로 bridge하며, `stream.respond` 후 lifecycle subscription refresh를 수행하는지 확인한다.
- 백엔드 테스트는 lifecycle/input thread stream이 broker rotation을 넘어 같은 subscription으로 다음 run 이벤트를 받는지, idle DB replay polling이 과도하지 않은지 확인한다.
- E2E는 `frontend/e2e/chat-langgraph-v3.spec.ts`에서 live state, HITL approve, subagent output, artifacts, usage tooltip, reload/replay, history, public share를 한 흐름으로 검증한다.

## 작성기에서 전송한 첨부

작성 중 취소한 파일이 서버에 남지 않도록 첨부 업로드는 전송 시점까지 미룬다. 작성기 안에서는 임시 ID로 첨부를 구별하고, 업로드가 끝나면 서버가 돌려준 ID로 메시지와 연결한다. 첨부를 메시지 본문에도 넣으면 말풍선에 파일 칩과 링크가 함께 표시되므로 어댑터는 본문용 콘텐츠를 비워 둔다. [첨부 어댑터](../../frontend/src/lib/chat/attachment-adapter.ts)

## 분기를 복원하는 메시지와 체크포인트

기존 메시지 배열 API는 선택된 분기의 발화만 돌려준다. 형제 답변으로 이동하려는 화면은 부모·형제 ID와 체크포인트가 함께 든 응답을 읽는다. 형제 순서에 맞는 체크포인트를 골라야 같은 답변으로 돌아간다. 고정한 요약도 화면에서 실제로 보이는 메시지를 가리킨다. 스트리밍 중 같은 턴의 답변이 교체되면 표시 ID를 유지하되, 다른 턴이 같은 공급자 ID를 재사용하면 서로 구분한다.

사용자가 실행 근거를 여는 동안 같은 라이브 메시지의 체크포인트가 처음 확정되면 그 조회를 이어간다. 이미 확정된 체크포인트에서 다른 값으로 바뀌면 조회를 닫는다. 새로 선택된 분기의 근거를 보려면 사용자가 다시 열어야 한다. [메시지 조회 API](../../frontend/src/lib/api/conversations.ts) · [체크포인트 조회](../../frontend/src/lib/hooks/use-conversation-history-evidence.ts) · [요약의 출처 연결 테스트](../../backend/tests/test_conversation_pinned_summaries_router.py)

## 대화 종료 후 평가와 실행 요약

메시지 배열과 실행 정보는 같은 조회 결과를 공유한다. 여러 메시지의 실행 요약도 한꺼번에 연결 정보를 읽으므로 스레드의 실행이 끝나는 시점에 함께 갱신한다. 중단된 실행은 활성 실행 목록에서 이미 빠졌을 수 있어, 새로고침 뒤에는 마지막 실행의 저장 상태를 확인한다.

평가를 누르면 SDK가 접수한 값을 즉시 표시하되, 저장 대상은 서버의 공개 메시지 ID로 확인한다. 답변이 막 끝나 기존 조회에 아직 없다면 앞서 진행 중이던 조회와 별도로 한 번 새로 읽는다. 이전 답변에 평가가 붙는 일을 막기 위해서다. [메시지 조회·갱신](../../frontend/src/lib/hooks/use-conversations.ts) · [실행 요약](../../frontend/src/components/chat/run-summary.tsx) · [피드백 복원](../../frontend/src/lib/chat/convert-message.ts)

## 첨부·생성 파일과 원본 메시지의 연결

작성기에서 업로드는 끝났지만 메시지 접수 응답을 받지 못하면 재시도에 기존 업로드 ID를 쓴다. 첨부의 메시지 ID는 실행 종료 때 채워질 수 있으므로 그때 대화 파일 목록을 다시 읽는다. 말풍선은 현재 권한으로 읽은 목록에서 해당 메시지의 첨부를 고른다. 공용 미리보기를 사용하더라도 텍스트 본문은 업로드와 산출물 각각의 API에서 읽는다.

오른쪽 패널의 생성 파일은 산출물 조회와 실시간 스트림을 함께 사용해 실행 중 추가된 파일을 놓치지 않는다. 산출물에서 대화로 돌아가는 링크는 실제 메시지 ID를 사용한다. 기존 `assistant_msg_id`에는 실행 ID가 저장돼 있어 말풍선을 찾을 수 없다. [전송 재시도의 첨부 처리](../../frontend/src/lib/ag-ui/chat-attachment-adapter.ts) · [실행 종료 시 파일 동기화](../../frontend/src/components/chat/use-files-run-sync.ts) · [파일 미리보기 검증](../../frontend/src/components/chat/__tests__/message-attachments.test.tsx) · [산출물 연결 필드](../../frontend/src/lib/types/artifact.ts)

## 보충 지시의 전달과 재시도

실행 중에는 Enter에 지정한 동작과 수정 키 조합으로 ‘대기열에 넣기’와 ‘지금 반영’을 선택한다. 현재 실행에 보낼 수 있는 동안에는 중단 버튼에 기본 초점을 두지 않는다. 전송이 진행 중일 때 다시 눌러도 중단 확인을 열지 않는다.

대기열과 실행 중 지시는 서버가 기록한 전달 위치와 발신자를 표시한다. 첨부·참조가 없는 이전 기록도 읽으며, 출처가 없는 구버전 보충 지시는 사용자가 보낸 것으로 해석한다. 승인 대기가 풀리면 보류된 지시가 재개 실행으로 옮겨갈 수 있다. 응답을 놓치면 원래 요청 ID로 영수증을 찾고, 재전송은 같은 요청 ID와 업로드로 한다. 접수가 확인된 초안만 비운다. 조회한 이력이 한 페이지를 채웠을 때는 이전 페이지에 보류 지시가 있을 가능성을 남겨, 되돌리기 직후 화면에서 사라지지 않게 한다. [실행 중 입력 확인](../../frontend/src/components/chat/run-steer-controls.tsx) · [보충 지시 영수증과 재시도](../../frontend/src/lib/hooks/use-conversation-run-steers.ts) · [이력 페이지 판정](../../frontend/src/lib/hooks/use-conversation-inbox.ts)

## 에이전트가 보낸 입력의 작성자

서버 메시지 역할이 사용자여도 실제 작성자는 다른 에이전트일 수 있다. 전송 기록의 작성자와 정해진 메시지 형식으로 발신자를 확인하고, 인용된 본문은 한 번만 디코딩해 발신자가 쓴 텍스트로 표시한다. 작성기의 이전 입력 불러오기는 이 기록을 제외하고 현재 스레드에서 사용자가 직접 보낸 문장만 복원한다. [받은 메시지 해석](../../frontend/src/lib/chat/inbox-message.ts) · [작성기 입력 이력](../../frontend/src/lib/chat/composer-history.ts)

## 실패한 답변에서 이어 쓰기

재시도는 현재 실패한 실행과 해당 메시지가 일치할 때만 제공한다. 이미 부분 출력이 있으면 확인된 응답 텍스트와 도구의 이름·상태로 새 초안을 만들고 사용자가 검토한 뒤 보내도록 한다. 원래 요청이나 도구 인자를 그대로 재전송하지 않아 이미 시작한 작업을 뜻하지 않게 반복하는 일을 막는다. [부분 출력 복구 검증](../../frontend/src/components/chat/__tests__/partial-stream-recovery.test.tsx)

## 입력 중 포커스나 입력 방식이 바뀔 때

모바일에서 전역 Assistant를 열면 대화 복원이 끝나도 입력란이 잠시 비활성화될 수 있다. 입력이 가능해졌을 때 한 번만 포커스를 옮긴다. 그전에 사용자가 키보드나 포인터로 대화 상자를 조작하면 사용자가 선택한 위치를 유지한다. [포커스 회귀 테스트](../../frontend/src/components/chat/__tests__/assistant-chat-focus.test.tsx)

좁은 화면에서 보조 대화를 닫고 본문으로 포커스를 옮겨도 미전송 텍스트와 선택한 참조는 보조 대화에 남긴다. 반응형 레이아웃이 작성기를 새로 마운트해도 같은 초안을 이어 쓸 수 있다. 한글 등 IME 조합 중 받아쓰기가 도착하면 조합 앞뒤의 텍스트가 그대로일 때만 합친다. 이미 다른 편집이 있었으면 입력란에 보이는 값을 유지한다. [보조 대화의 초안 보존](../../frontend/src/components/chat/side-chat/use-side-chat-draft.ts) · [조합 입력과 받아쓰기](../../frontend/src/components/chat/ime-safe-composer-input.tsx)

## 위임한 하위 작업을 다시 열 때

새로고침한 뒤 카드가 먼저 뜨고 하위 작업 결과가 늦게 도착할 수 있다. 이때 결과가 있는 카드는 펼치되 사용자가 이미 선택한 펼침 상태는 유지한다. 목록에서 선택한 작업이 사라져도 다음 페이지가 남아 있으면 ID로 다시 조회해 현재 열람할 수 있는 상세만 표시한다. 하위 작업에 지시한 뒤 응답을 받지 못한 경우에는 초안 내용이 바뀌기 전까지 같은 요청 ID를 사용해 중복 접수를 막는다. [완료된 하위 작업 복원 검증](../../frontend/e2e/chat-langgraph-v3-regressions.spec.ts) · [접근 확인과 지시 재시도](../../frontend/src/components/chat/right-rail/managed-child-task.tsx)

## 계획의 현재 상태와 메시지별 기록

스레드 위에는 복원된 현재 작업 목록을, 답변의 계획 카드에는 해당 시점의 목록을 표시한다. 스트리밍 로딩 패널은 파일 등 진행 정보만 표시해 같은 할 일을 중복하지 않는다. 빌더의 단계 타임라인은 전환할 때마다 새 호출로 들어오므로 마지막 카드 한 장에서 전체 단계를 보여 준다. 진행 단계가 지정되지 않았으면 첫 대기 단계로 현재 위치를 표시한다. [스레드의 계획 표시](../../frontend/src/components/chat/assistant-thread.tsx) · [빌더 단계 타임라인](../../frontend/src/components/chat/tool-ui/phase-timeline-ui.tsx)

## 스트림에서 도구와 생성형 UI를 표시하는 조건

도구 카드는 인자가 완성되기 전에도 호출되므로 부분 JSON의 배열과 항목을 확인하고 준비된 내용부터 그린다. 생성형 UI는 등록한 종류에 대해 속성 검증을 통과한 데이터만 정해진 assistant-ui 데이터 파트로 전달한다. 데이터가 메시지 텍스트보다 늦게 도착해도 다시 렌더하도록 메시지 변환 캐시의 변경 판단에 포함한다.

답이 필요한 연속 질문은 호출마다 독립된 카드로 유지한다. 승인 요청은 같은 인터럽트에 속한 것만 묶어 함께 결정할 수 있다. 빌더의 명확화 질문은 백엔드 실행을 멈추지 않으므로 선택 시간이 지나면 입력만 닫고 별도 재개 요청을 보내지 않는다. [부분 인자 렌더링 검증](../../frontend/src/components/chat/tool-ui/__tests__/partial-streaming-args.test.tsx) · [생성형 UI 등록](../../frontend/src/lib/chat/data-ui-registry.ts) · [메시지 캐시 갱신](../../frontend/src/lib/chat/langgraph-runtime/message-list.ts) · [질문·승인 그룹 기준](../../frontend/src/lib/chat/tool-group-meta.ts)

## 이름이 달라진 검색 도구의 결과 복원

사용자가 검색 도구 이름을 바꿀 수 있으므로 등록 이름 외에도 제목과 링크를 갖춘 결과 배열로 검색 카드를 판별한다. 이전 이름으로 저장된 대화도 열 수 있도록 기존 등록 이름을 인식한다. 복원된 연구 검색에서 오류 표시가 빠졌다면 공급자와 결과가 들어 있는 성공 응답의 형식을 확인해 ‘검색 결과 없음’과 ‘조회 실패’를 구분한다. 썸네일은 공급자마다 호스트가 달라 허용한 URL 스킴을 확인한 후 브라우저에서 지연 로드한다. [검색 결과 형식 판별](../../frontend/src/lib/chat/search-results.ts) · [검색 카드 복원·표시](../../frontend/src/components/chat/tool-ui/search-tool-ui.tsx)

## MCP 앱 리소스의 대화 범위

같은 MCP 리소스 URL을 여러 대화에서 열어도 각각의 권한으로 조회해야 한다. SDK가 원격 호스트를 구별하는 URL에 대화 ID를 포함해 이전 대화의 조회 함수를 재사용하지 않도록 한다. [리소스 조회 범위 검증](../../frontend/src/lib/chat/mcp-apps/__tests__/renderer.test.tsx)

## 마지막 입력의 점유율과 누적 비용

컨텍스트 게이지에는 마지막 응답을 만들 때의 입력 토큰 수를 사용한다. 세션 누계에는 앞선 실행과 출력 토큰도 들어 있어 현재 점유율을 과장한다. 공급자가 반환한 사용량을 우선하고 빠진 비용·소요 시간은 보강된 사용량 기록에서 읽는다. 개별 메시지 비용을 계산할 수 없는 이력 조회에서도 대화 합계가 있으면 그 값을 누적 비용으로 표시한다. [사용량 병합 검증](../../frontend/src/lib/chat/langgraph-runtime/__tests__/usage-timing-flow.test.ts) · [최근 응답 사용량 상태](../../frontend/src/lib/stores/chat-store.ts) · [대화 비용 합계](../../frontend/src/lib/types/index.ts)

## 실행 중인 메시지의 로딩 표시

메시지 변환기는 스트리밍 중인 일부 메시지에만 표시를 남긴다. 변환 표시가 없어도 assistant-ui가 메시지를 실행 중으로 보고하면 로딩 상태를 보여 준다. 두 경우 모두 스레드가 실행 중일 때만 표시해, 완료 후 메시지에 남은 상태로 로딩 표시가 다시 뜨지 않게 한다. [표시 조건](../../frontend/src/components/chat/assistant-message-loading.tsx) · [SDK 상태에 따른 표시 검증](../../frontend/src/components/chat/__tests__/assistant-message-loading.test.tsx)
