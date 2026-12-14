# ADR-020: Chat Run AG-UI Adapter

Status: Accepted  
Date: 2026-06-11

## Context

아래 P6 계약과 검증 항목은 최초 어댑터 도입 시점의 기록이다. 이후 표준 채팅 경로의 동작은 후속 결정에 기록했다.

`docs/superpowers/plans/2026-06-10-durable-chat-run-lifecycle.md`의 P6는 향후 채팅 통신을 AG-UI로 전환할 때, 현재 구현 중인 durable run lifecycle과 충돌하지 않도록 migration seam을 미리 만들어 두는 단계다.

현재 Moldy 채팅은 다음 계약 위에서 안정화되어 있다.

- Primary POST stream: `/api/conversations/{conversation_id}/messages`
- Durable attach stream: `/api/conversations/{conversation_id}/runs/{run_id}/stream`
- 저장 이벤트: `message_events.events`
- 실행 상태: `conversation_runs`
- 프론트 소비자: `useChatRuntime`의 Moldy `SSEEvent` switch

AG-UI 공식 문서 확인 기준(2026-06-11):

- `@ag-ui/core`는 이벤트 기반 아키텍처와 core event type을 제공한다. 공식 overview는 `npm install @ag-ui/core`를 안내한다.  
  Source: <https://docs.ag-ui.com/sdk/js/core/overview>
- `@ag-ui/client`는 frontend/client 연결과 `AbstractAgent`, `HttpAgent`, middleware를 제공한다. 공식 overview는 `npm install @ag-ui/client`를 안내한다.  
  Source: <https://docs.ag-ui.com/sdk/js/client/overview>
- Core event type에는 `RUN_STARTED`, `RUN_FINISHED`, `RUN_ERROR`, `TEXT_MESSAGE_START`, `TEXT_MESSAGE_CONTENT`, `TEXT_MESSAGE_END`, `TOOL_CALL_START`, `TOOL_CALL_ARGS`, `TOOL_CALL_END`, `TOOL_CALL_RESULT`, `CUSTOM` 등이 포함된다.  
  Source: <https://docs.ag-ui.com/sdk/js/core/events>
- 공식 middleware 가이드는 기존 프로토콜을 AG-UI event로 변환하는 bridge 방식을 권장 사용 사례로 설명한다.  
  Source: <https://docs.ag-ui.com/quickstart/middleware>

## Decision

P6에서는 AG-UI SDK를 production dependency로 즉시 도입하지 않는다. 대신 backend에서 Moldy SSE 이벤트를 AG-UI core event shape로 변환하는 adapter endpoint를 추가하고, frontend는 feature flag로 그 endpoint를 소비한 뒤 기존 `SSEEvent`로 되돌린다.

이 결정의 이유:

- 현재 채팅 안정성의 핵심은 `conversation_runs`와 `message_events`에 있다. AG-UI 전환이 이 durable lifecycle을 우회하면 새로고침/세션 이동/취소 복구 기능이 다시 흔들린다.
- AG-UI 이벤트 계약은 현재 Moldy UI가 필요로 하는 usage/status/artifact/memory/interrupt 정보를 모두 1:1 표준 필드로 담지 않는다. 손실 없는 전환을 위해 `rawEvent`와 `CUSTOM.value.payload`에 Moldy payload를 보존한다.
- AG-UI SDK dependency는 전체 primary POST protocol, abort contract, message snapshot/store contract를 정리하는 다음 단계에서 넣는 편이 안전하다.

## Backend Contract

새 endpoint:

```text
GET /api/conversations/{conversation_id}/runs/{run_id}/ag-ui-stream
```

Headers:

```text
X-Run-Id: {run_id}
X-Resume-Mode: live | replay | stale
X-Stream-Protocol: ag_ui
```

Resume:

- `last_event_id` query와 `Last-Event-ID` header를 모두 지원한다.
- AG-UI 이벤트 id는 `{moldy_source_event_id}:ag:{index}` 형식이다.
- 한 Moldy 이벤트가 여러 AG-UI 이벤트로 분리되는 경우에도 DB replay에서는 AG-UI event id 단위로 정확히 이어받는다.
- Live broker attach에서는 source event가 아직 broker buffer에 있으면 AG-UI event id 단위로 이어받고, buffer 밖이면 기존 source event 기준 attach로 degrade한다.

## Event Mapping

| Moldy SSE | AG-UI |
|---|---|
| `message_start` | `RUN_STARTED` + `TEXT_MESSAGE_START` |
| `content_delta` | `TEXT_MESSAGE_CONTENT` |
| `message_end(status=completed/canceled)` | `TEXT_MESSAGE_END` + `RUN_FINISHED` |
| `message_end(status=failed)` | `TEXT_MESSAGE_END` + `RUN_ERROR` |
| `error` | `RUN_ERROR` |
| `tool_call_start` | `TOOL_CALL_START` + `TOOL_CALL_ARGS` + `TOOL_CALL_END` |
| `tool_call_result` | `TOOL_CALL_RESULT` |
| `file_event` | `CUSTOM(name="moldy.file_event")` |
| `memory_*` | `CUSTOM(name="moldy.memory_*")` |
| `interrupt` | `CUSTOM(name="moldy.interrupt")` |
| `stale` | `CUSTOM(name="moldy.stale")` |

## Frontend Contract

Feature flag:

```dotenv
NEXT_PUBLIC_CHAT_STREAM_PROTOCOL=moldy_sse  # default
NEXT_PUBLIC_CHAT_STREAM_PROTOCOL=ag_ui
```

`streamResumeAttach`는 flag가 `ag_ui`일 때 `/ag-ui-stream`을 호출한다. 수신한 AG-UI 이벤트는 `agUiEventToMoldyEvents`로 기존 Moldy `SSEEvent`로 변환한다. 따라서 `useChatRuntime`의 렌더링, artifact, interrupt, stale, usage, cancel handling은 재작성하지 않는다.

P6의 범위는 durable attach/resume stream이다. Primary POST stream 자체의 AG-UI request/response 전환은 별도 phase에서 진행한다.

## 후속 결정 · 표준 클라이언트의 새 메시지 접수

표준 AG-UI 클라이언트는 발송할 때 이전 대화 전체를 포함할 수 있다. 새 메시지 접수 경로는 마지막 사용자 메시지만 현재 입력으로 받는다. 이전 발화, 사용 가능한 도구, 실행 정책과 미결 승인은 서버가 저장한 상태에서 다시 구성한다. 그래야 재접속한 탭이 이전 화면을 전송해도 이미 끝난 승인이나 바뀐 도구 권한을 되살릴 수 없다. `test_ag_ui_command_http.py`는 이전 발화와 도구를 함께 보낸 경우에도 같은 접수 기록으로 재시도되는지 확인한다.

## Consequences

Positive:

- AG-UI 전환을 시작해도 durable run lifecycle, 취소, stale, replay, artifact finalization을 그대로 재사용한다.
- AG-UI event id와 Moldy source event id의 관계가 명시적이라 trace/debug가 가능하다.
- 기존 UI는 feature flag off 상태에서 완전히 동일하게 동작한다.

Tradeoffs:

- AG-UI SDK를 직접 사용하지 않으므로 runtime schema validation은 자체 테스트로 보장한다.
- Primary POST stream은 아직 Moldy SSE다. AG-UI flag는 새로고침/세션 이동/네트워크 재연결 attach 경로부터 검증한다.
- Live broker buffer 밖으로 밀린 AG-UI id는 source event 기준으로 degrade한다. DB replay에서는 AG-UI id 단위 정확도가 유지된다.
- source event마저 buffer 밖이면 `stale(reason="broker_gap")` 마커를 먼저 emit하고 buffer 잔여분 전체를 replay한다 (Moldy `/stream`과 동일한 degrade). 이때 buffer에서 `message_start`까지 evict된 긴 turn은 replay에 `TEXT_MESSAGE_START`가 없을 수 있다 — Moldy 클라이언트는 `content_delta`를 무조건 누적하므로 영향이 없지만, 표준 AG-UI 클라이언트는 START 없는 CONTENT를 버릴 수 있다. AG-UI flag를 표준 클라이언트에 노출하기 전에 gap 시 합성 `TEXT_MESSAGE_START` 주입을 검토한다.

## Verification

브라우저 검증에서는 AG-UI 종료 이벤트를 받은 뒤 SDK가 같은 HTTP 응답을 정상적으로 끝까지 읽어야 전송 완료로 인정한다. 같은 명령을 재시도하면 서버가 동일한 실행 접수 정보를 반환할 수 있다. 따라서 재시도 응답에서 관찰한 EOF를 앞선 요청이 완료됐다는 근거로 쓸 수 없다. [응답 스트림 판독](../../frontend/e2e/helpers/ag-ui-complete-response-reader.ts) · [요청별 완료 판정](../../frontend/e2e/helpers/ag-ui-complete-response.ts)

P6 gate:

- Backend adapter unit test: Moldy event별 AG-UI mapping과 split-event resume.
- Backend router test: live broker `/ag-ui-stream`, terminal replay `/ag-ui-stream`.
- Frontend adapter unit test: AG-UI event를 기존 Moldy `SSEEvent`로 복원.
- Frontend stream attach unit test: `NEXT_PUBLIC_CHAT_STREAM_PROTOCOL` flag delegation.
- E2E: `moldy_sse`와 `ag_ui` 두 protocol로 chat run lifecycle spec을 각각 통과.

## 후속 결정 · 표준 채팅의 실행과 복원

### 명령 접수와 실행 재시도

서버는 입력을 먼저 접수하고 작업자가 이를 가져갈 때 실제 실행을 연결한다. 명령의 대화와 요청 ID로 접수 기록을 찾아 같은 사용자·대화의 실행인지 확인한다. 실행 ID의 선할당이나 취소 기록만으로는 작업자가 시작했다고 볼 수 없다. 큐 조회에 이전 접수도 함께 들어오므로 명령을 특정할 수 없을 때는 가장 최근 접수가 하나로 결정될 때만 따라간다. 예전 북마크의 물리 실행 UUID는 기존 소유 범위 안에서 해석한다. 대화를 삭제할 때는 영수증과 실행의 참조를 커밋 시점에 검사해 삭제 순서에 의존하지 않는다.

접수 응답을 잃으면 같은 요청 ID와 원래 입력을 사용한다. 서버는 명시적으로 제출한 필드와 확장 값, 명시적 null까지 정규화해 비교한다. 키 없는 다이제스트 비교는 해당 형식으로 저장된 과거 영수증에만 적용한다. 이미 스트림을 받기 시작했다면 조회로 접수를 확인한다. 사용자가 **실패한 실행을 다시 시도**하면 실패한 실행의 저장 입력으로 새 명령을 만든다. 이 구분이 있어야 응답 유실이나 큐 내용 변경 때문에 같은 그래프 입력이 두 번 실행되지 않는다.

웹 컴포저는 자신이 생성한 사용자 턴에만 자체 명령 ID를 부여한다. UUID의 난수 값을 자음으로 인코딩해 숫자열이나 이름처럼 읽히지 않게 한다. 독립 작업의 접수 복구에는 요청 ID와 지문만 저장해 지시문을 브라우저 저장소에 남기지 않는다. 저장소를 쓸 수 없는 동안은 메모리에서 ID를 유지한다. [접수 검증](../../backend/tests/test_ag_ui_start.py) · [다이제스트 호환성](../../backend/tests/test_ag_ui_request_digest.py) · [실행 조회](../../backend/app/services/ag_ui_commands.py) · [독립 작업 복구](../../frontend/src/lib/chat/independent-job-request.ts)

### 큐의 분기 선택과 입력 보존

앞선 작업이 분기를 더 진행할 수 있으므로 대기 입력의 체크포인트는 큐에서 실행 차례를 얻을 때 확인한다. 선택한 분기를 확정할 수 없으면 재선택이나 체크포인트 저장소 복구를 기다린다. 구 작업자가 분기 고정 없이 항목을 가져가면 실행 생성까지 롤백한다. 이전에 잘못 접수된 항목은 물리 실행에 잠금을 걸고 아직 시작되지 않았음을 확인한 경우에만 정정한다. 기본 분기를 뜻하는 표지는 SQLite와 PostgreSQL 모두 JSON 불리언으로 판정한다.

화면은 서버 대기열을 읽어 탭을 다시 열어도 같은 입력을 관리할 수 있게 한다. 컴포저는 수락이 확인될 때까지 본문을 유지한다. 인용 자료는 대화 변경이나 메시지 접수에 맞춰 정리해 늦은 실행 조회가 다음 초안을 지우지 않게 한다. 출력 정책 버전이 바뀌면 큐 컨트롤러와 캐시도 교체한다. [큐의 분기 재확인](../../backend/app/services/ag_ui_queue_branch.py) · [구 작업자 보호](../../backend/alembic/versions/i52_ag_ui_queue_claim_guard.py) · [컴포저 접수](../../frontend/src/lib/ag-ui/chat-queue-composer.ts) · [정책별 큐](../../frontend/src/lib/chat/message-queue/use-server-message-queue.ts)

### 새 입력으로 인정하는 범위

그래프에는 지원하는 실행 옵션, 사용자 텍스트, 해당 범위에서 읽을 수 있는 파일 참조만 넣는다. 파일만 보낸 턴에 사용자 문장을 만들어 붙이지 않는다. 서버가 생성한 메시지 ID는 검사 정책에서 호출자가 보낸 값과 구분할 수 있어야 한다. 공개 입력 검사는 기존 사전형 본문과 OpenAPI 표현을 보존한다. 메시지 봉투에 있는 작성자·검사·보충 지시 표지는 런타임만 정할 수 있고, 본문 블록에 같은 이름의 키가 있으면 사용자 데이터로 취급한다.

에이전트 수신함에서 온 입력은 대화와 큐에서 출처를 보존하고 사용자 편집·분기·즉시 반영 대상으로 제공하지 않는다. 실행 중 보충 지시는 서버에 커밋한 영수증으로 전달을 확인한다. SDK가 보충 지시를 도우미 자리에 놓더라도 루트 이벤트나 복원 기록에 따라 사용자 지시로 표시한다. 과거 입력에 ID가 빠졌으면 기존 복구 기록을 대조해 중복 삽입을 막는다. 인증된 입력 요청만 대기 상태를 진행시키며, 뒤늦은 지시가 앞선 출력을 가리지 않게 한다. 복구용 상태 구조는 유지하되 내부 작업 채널의 값은 공개하지 않는다. [공개 그래프 입력](../../backend/app/schemas/conversation_graph_input.py) · [입력 수락 테스트](../../backend/tests/test_ag_ui_start_input.py) · [지시 복원](../../backend/app/services/conversation_steer_history.py) · [작성자별 표시](../../frontend/src/components/chat/assistant-thread-message-renderers.tsx)

### 구독의 종료와 실행의 종료

서버의 종료 이벤트를 처리한 뒤 스트림이 닫히기 전에 연결이 끊기면 SDK가 같은 실행에 대해 오류를 한 번 더 알릴 수 있다. 이때만 SDK가 전송 취소로 생성한 `RUN_ERROR`를 무시한다. 서버가 보낸 오류와 종료 이벤트를 받기 전의 연결 중단은 기존 방식대로 처리한다. [전송 계층 테스트](../../frontend/src/lib/ag-ui/__tests__/moldy-agent-transport.test.ts)

실행 생성과 대화 저장은 작업자가 맡는다. 화면에는 마운트된 채팅당 전송 세션 하나를 두고 React가 즉시 재연결할 때는 이를 재사용한다. 문서를 떠나면 실제로 읽고 있던 SDK 구독을 해제한다. 로컬 구독 해제와 네트워크 오류를 구별해야 접수된 실행을 그대로 다시 열 수 있다. 이력 가져오기와 재접속은 읽기 전용이며 승인 재개에는 결정만 보낸다. SDK가 보관한 실행 설정을 다시 제출하지 않는다.

예상보다 일찍 EOF가 오거나 조회 결과가 늦으면 서버 스냅샷이 가리키는 실행에 다시 연결한다. 큐에 남아 있는 이전 실행 ID로 중지하지 않고, 현재 실행 연결을 재확인한다. 첫 답변이 오기 전에 취소되면 선택한 분기의 물리 실행으로 요약을 조회한다. 응답에는 현재 활성 실행과 가장 최근 실행을 구분해 이미 끝난 취소도 복원할 수 있게 한다. 후속 제안은 성공 여부를 알 수 있는 경로에서는 이 탭이 확인한 성공 뒤에만 생성한다. 재생이나 승인 대기로도 SDK의 로딩은 끝날 수 있기 때문이다. [클라이언트 세션](../../frontend/src/lib/ag-ui/use-chat-session.ts) · [서버 이력 복구](../../frontend/src/lib/ag-ui/use-durable-ag-ui-history.ts) · [실행 중지 대상](../../frontend/src/lib/ag-ui/moldy-agent.ts) · [취소 요약](../../frontend/src/lib/ag-ui/use-canceled-run-summary.ts)

### 재생 커서와 읽기 권한

스트림은 응답 헤더를 보내기 전에 접근을 확인한다. 새 SDK 연결에는 권한이 있는 실행의 시작부터 일관된 이벤트 순서를 제공한다. 커서는 분기와 이미 공개한 데이터의 범위를 나타낸다. 서명된 과거 커서의 형식을 보존하며 첫 이벤트 이전의 시작 위치도 첫 기록이 생긴 뒤 유효하다. 다음 프레임을 미리 읽었더라도 전달 직전에 권한을 재확인한다. 비공개 루트 텍스트는 대화 소유자·실행·공개 상태를 다시 확인하면 되어 토큰마다 관련 없는 자식과 파일 권한을 모두 재구성할 필요가 없다.

권한 또는 큐에서 실행으로의 연결이 바뀌면 이미 보낸 부분이 새로 허용된 내용과 같을 때만 이어 보낸다. 체크포인트는 별도 저장소에 있으므로 이를 읽은 뒤 사용자와 선택 분기를 다시 확인한다. 공개할 수 없는 탐색 ID는 제외하고, 앞선 내용이나 분기가 확인되지 않으면 새 스냅샷을 요구한다. 실행 종료 행보다 출력 저널이 늦게 커밋될 수 있으므로 제한된 시간 동안 종료 증거를 기다린다. 스냅샷은 자신이 읽은 시점 너머의 완료를 보장하지 않는다. [스트림 인가](../../backend/app/services/ag_ui_read.py) · [권한 변경과 커서 검증](../../backend/tests/test_ag_ui_read_scope_refresh.py) · [이전 커서 호환성](../../backend/tests/test_ag_ui_read_cursor.py) · [종료 시점 검증](../../backend/app/services/ag_ui_read_projection.py)

### 선택한 분기와 화면의 메시지 ID

사용자에게 표시할 메시지 ID와 체크포인트 내부의 메시지 ID는 따로 보존한다. 공급자가 같은 ID를 다시 쓸 수 있으므로 피드백·사용량·고정 요약·파일 이동은 현재 허용된 턴 하나에 연결할 수 있을 때만 적용한다. 메시지에 대한 동작은 선택된 분기의 루트 행과 끝 체크포인트를 확인하며, 사용자 입력에는 서버가 수락할 때의 표시 정책을 적용한다. 보충 지시가 있는 턴에서는 마지막 답변이 실행 조작을 맡는다.

분기 선택기는 첫 갈림점에서 형제의 순서와 현재 위치를 제공한다. 선택되지 않은 형제의 ID도 같은 규칙으로 만들어 선택을 바꿔도 링크가 유지되고 다른 분기의 본문까지 드러나지 않는다. 분기나 실행이 바뀌면 이전 조회를 무효화하고 끝을 확정할 수 없으면 SDK의 마지막 행을 임의로 선택하지 않는다. 같은 메시지가 두 분기에 남을 수 있으므로 편집을 열 때와 저장할 때 대상을 다시 맞춘다. 편집에 포함된 자료 참조는 LangGraph의 이력 덮어쓰기 값을 만들기 전에 변환해 원래 분기와 수정 내용을 보존한다.

화면에 다시 초점이 오면 이미 연 이력 범위의 권한을 재확인하고 페이지 수는 유지한다. 새 명령은 이전 실행의 조회를 무효화하고 뒤따르는 갱신은 합친다. 읽기 전용 표시 변경은 첫 이력 가져오기를 중단하지 않는다. [턴에 대한 동작](../../frontend/src/lib/ag-ui/chat-message-identity.ts) · [이력과 페이지 갱신](../../frontend/src/lib/ag-ui/chat-history.ts) · [형제 분기 목록](../../backend/app/services/ag_ui_snapshot_history.py) · [편집 입력 변환](../../backend/app/services/conversation_fork_input.py)

### 도구 호출의 원본 턴과 위임 경로

늦게 온 활동이나 도구 결과는 허용된 조상 분기 안에서 물리 실행, 발행 메시지, 자식 경로와 호출 ID를 함께 확인해 원래 도우미 턴에 붙인다. 한 이벤트에 여러 결과가 있으면 해당 항목의 접수 기록까지 맞춘다. 공급자의 인쇄 가능한 식별자는 구두점과 유니코드를 포함해 보존한다. 이름이 같은 부분 호출은 ID가 확인됐을 때만 중복을 제거한다. 예전 병렬 호출에서 발행자를 하나로 정할 수 없으면 결과를 연결하지 않는다. 호출을 식별했다는 사실만으로 편집이나 하위 작업을 조작할 권한은 생기지 않는다.

자식이 부모의 도구 결과를 반환할 수 있으므로 실행한 경로와 발행한 도우미를 각각 보존한다. 구조 노드나 형제의 같은 호출 ID로 부모를 추정하지 않는다. 생명주기 증거를 기다리는 동안 공개 상태를 보관하고 SDK가 시작 이벤트를 생략한 경우 첫 공개 프레임에서 호출을 구성한다. 임시 진행 표시를 실제 실행에 연결할 때는 확인한 뒤 화면 키만 바꾸고 내부 경로와 개체 ID는 유지한다. 과거 완료된 자식은 뒤에 다른 도구가 실행을 멈췄어도 자기 루트의 위임 기록으로 판단한다.

인수 전송 종료와 도구 실행 완료도 따로 처리한다. 복원된 메시지만으로 스트림 종료를 확정하지 않으며, 종료 프레임이 가리킨 하위 작업만 완료·대기로 바꾼다. 독립된 형제의 상태와 끝나지 않은 자식의 텍스트는 그대로 둔다. [도구 발행자 판별](../../backend/app/agent_runtime/ag_ui_v1_calls.py) · [자식 호출 경로](../../backend/app/agent_runtime/ag_ui_v1_children.py) · [SDK 트리 복원](../../backend/tests/test_ag_ui_snapshot_projection.py) · [초기 진행 표시](../../frontend/src/lib/ag-ui/activity-native-summary.ts)

### 승인 재개와 하위 작업 권한

이력에 남은 승인 카드나 그래프 전체의 일시 중단 상태만으로는 응답할 수 없다. 선택된 최신 체크포인트와 승인 항목 전체, 각 항목의 소유 실행을 맞춘다. 루트와 자식에 같은 항목이 나타나면 관찰한 경로로 소속을 하나로 정할 수 있을 때만 공개한다. 느린 검사나 외부 권한 조회 뒤에는 결정을 다시 확인한다. 편집 초안은 같은 체크포인트의 권한이 유지될 때만 보존하고, 정책이 바뀌면 같은 도구 ID라도 표시 인수를 다시 구성한다. 제출한 묶음은 SDK에서 재개 대기가 해소될 때까지 잠가 두 번 제출되는 일을 막는다. 서버는 승인 결정과 재개 실행, 이를 처리할 작업을 한 트랜잭션에 기록한다.

재개를 건너온 결과는 원래 발행과 정확한 부모 체크포인트에서 이어진 실행임이 확인돼야 한다. 구버전 재개는 첫 커밋 체크포인트를 복원하고 이번 재개가 소비한 승인 항목만 인정한다. 예전 자식의 미결 출력도 원래 물리 실행과 권한이 확인된 자식 범위 안에서만 읽는다. 자식 상세와 작업 명령 권한은 현재 대화에서 서버가 확인한 지속 ID로 조회한다. 루트의 SDK 발견 목록에 나타난 사실은 자식 상세 권한을 주지 않는다. 직접 상세를 제공하던 구 대화는 서버가 명시적으로 허용한 경우만 지원한다. [승인 가능 여부](../../frontend/src/lib/ag-ui/approval-admission.ts) · [재개 전후 호출 연결](../../backend/tests/test_ag_ui_tool_continuations.py) · [하위 작업 접근](../../frontend/src/components/chat/__tests__/child-task-stream-identity.test.tsx) · [결정과 작업의 저장](../../backend/tests/test_run_commands.py)

### 스냅샷과 과거 저널의 조합

공개 본문과 호출 구조는 선택된 커밋 체크포인트에서 읽는다. 도구 인수와 결과, 사용량·자식 호출처럼 별도로 붙는 값은 해당 실행과 턴을 증명하는 공개 저널에서만 보충한다. 체크포인트에 일부 출력이 있어도 저널에 확정되지 않았을 수 있다. 과거 저널이 없거나 선택한 분기와 공유한 지점보다 나중의 자료라면 선택한 체크포인트를 따른다. 현재 루트 턴의 빠진 이벤트만 보완하며 네이티브·합성 단계의 중복을 제거한다. 처음 복원한 압축 경계는 다음 변화의 기준으로 쓴다. 내부 도구 선택 응답과 모델만 읽는 지시는 메시지 역할에 관계없이 대화에서 제외한다.

구버전 저널은 루트 소속, 이벤트 형식, 1부터 시작하는 원본 순서가 같은 실행을 가리킬 때만 이어 붙인다. 공개 가능한 필드만 사용하고 과거 프롬프트 사본·진단 오류·직렬화된 메모리를 노출하지 않는다. 메시지 연결이 없던 텍스트에는 턴 ID를 부여하고 완료 이벤트의 본문으로 빠진 끝부분을 복원한다. 완료 근거가 없거나 위임·파일 본문이 섞여 누구의 출력인지 구별할 수 없으면 복원하지 않는다. 연결 정보가 없는 구 대화의 이력 복원에서는 물리 실행을 별도로 제외한다.

과거 턴과 현재 이력을 합칠 때는 저장 순서와 부모 관계를 보존한다. 오래되거나 날짜가 없는 항목이 활성 분기 끝을 밀어내지 않게 한다. 재사용된 ID는 순서까지 따져 한 턴으로 결정되는 경우에만 연결한다. 과거 실행의 소속 정보가 전혀 없으면 허용된 부모에서 복구한다. 물리 UUID 대체 조회는 영수증이 없는 해당 구 실행에 한정해 공개 ID 충돌이 권한으로 쓰이지 않게 한다. [체크포인트·저널 결합](../../backend/tests/test_ag_ui_snapshot_messages.py) · [이전 이력 병합](../../backend/tests/test_ag_ui_snapshot_legacy_assembly.py) · [연결 정보가 없는 이력](../../backend/tests/test_ag_ui_snapshot_legacy.py) · [저널 재생 검증](../../backend/tests/test_ag_ui_journal.py)

### 파일·위젯·메모리의 현재 열람 권한

MCP 앱 결과의 출처를 기록하지 못하면 앱 위젯을 붙이지 않고 일반 도구 결과를 전달한다. 파일 인덱스도 스트림의 성공 조건에서 분리한다. 인덱스 준비나 도구 실행 후 파일 수집이 실패하면 해당 산출물 이벤트를 생략하고 응답 전달을 계속한다. [MCP 앱 바인딩](../../backend/app/agent_runtime/mcp_cache.py) · [산출물 이벤트 수집](../../backend/app/agent_runtime/protocol_side_effects.py)

이벤트에 남는 파일·메모리 알림과 위임 상태는 참조다. 대화 복원 시 현재 사용자가 읽을 수 있는 버전과 설명을 다시 조회하고, 조회 대기나 거부 중에는 이전에 보인 설명을 재사용하지 않는다. 활동 요약에는 공개 식별자와 상태만 포함한다. 도구 인수, 모델 출력, 내부 승인 지시는 요약을 펼치는 것만으로 노출되지 않는다.

생성 파일 목록은 산출물 이벤트에서 구성한다. 운영 환경에서 파일은 디스크에 있을 수 있어 그래프의 파일 채널만으로 목록을 만들 수 없다. 첨부는 편집·재생성 분기가 활성화된 다음 읽기와 같은 체크포인트에서 메시지에 연결하되, 연결 실패로 실행 종료가 막히지 않게 한다. 파일 미리보기와 이미지 설명은 파일 ID 외에 해당 답변 또는 분기의 질문까지 식별할 수 있어야 표시한다. 파일 목록 조회와 재접속은 저장된 설명만 읽으므로 조회 자체가 모델 호출을 일으키지 않는다.

위젯은 현재 실행의 비공개 바인딩과 화면에 보이는 원래 호출 하나가 대응할 때만 공개 참조를 내보낸다. 상세 데이터는 해당 뷰어가 열린 동안에만 유지한다. 공유 대화의 캐시는 공유 토큰과 활성 분기 체크포인트별로 나누고 도구·스킬 표시는 공개용으로 걸러진 턴별 이벤트에서만 구성한다. 예전 대화에 이벤트가 없으면 해당 목록은 비워 둔다. [파일 조회](../../frontend/src/lib/ag-ui/activity-file-hydration.ts) · [이미지 설명 권한](../../backend/tests/authz/test_image_description_chat.py) · [위젯 복원](../../backend/tests/test_ag_ui_snapshot_widgets.py) · [공유 대화 표시](../../backend/app/services/share_public_view.py)

### 공개 활동과 생성형 카드의 내용

압축·자식 이름·스킬 드래프트·제외된 기능 수처럼 텍스트 외에 전달할 상태는 이름이 있는 이벤트로 전송한다. 위임 대상의 이름은 대화별 매핑으로 표시할 때만 바꿔서 SDK 실행과 체크포인트에는 원래 식별자가 남는다. 압축 중간 토큰과 생성한 요약은 내부에 두고 화면에는 압축 표지와 이력 참조를 보낸다. 과거 저장 형식도 인식하되 실제 오프로딩된 기록만 논리 ID로 변환해 비슷한 모양의 일반 도구 데이터를 바꾸지 않는다. 스킬 빌더는 파일과 검증 문제의 요약만 표시해 초안 본문이나 자격증명이 카드에 섞이지 않게 한다.

생성형 카드의 종류는 서버에서 제한하고 렌더러는 종류별 속성을 검증한다. 표의 셀은 텍스트로 표시해 모델이 반환한 마크업이 실행되지 않게 한다. 터미널 카드는 표준 출력을, 파일 칩은 생성 파일 참조를 맡아 같은 파일을 양쪽에 중복 표시하지 않는다. [대화별 이름 매핑](../../frontend/src/lib/stores/chat-subagent-names.ts) · [과거 압축 기록](../../backend/tests/agent_runtime/test_offload_protocol_projection.py) · [빌더 카드 요약](../../backend/app/agent_runtime/protocol_redaction.py) · [생성형 카드 타입](../../backend/app/schemas/ui_data.py)

### 스트림 순서와 종료 시점

그래프를 소유한 태스크가 직접 이벤트를 읽어 취소와 컨텍스트 변수가 생산자에게 전해지게 한다. 텍스트는 메시지 블록 순서대로 확정된 앞부분부터 내보낸다. 빠른 변경은 묶고 느린 응답에는 대기 상한을 둔다. 이미 전달한 부분을 확인할 수 없거나 닫힌 메시지 ID를 다시 열어야 하면 그 ID로 전송을 계속하지 않는다.

네이티브 종료 시 원래 커서는 연결된 사용량 기록에 보존한다. 이전 스트림에서는 검사한 텍스트와 사용량을 도구 조각과 독립적으로 모으고, 한 원본이 여러 조각으로 나뉘면 마지막 조각에 수신 커서를 둔다. 성공 종료에서 남은 내용을 내보내야 클라이언트가 중복이나 누락 없이 이어받을 수 있다. 성능 검증은 공급자 조각의 순번으로 커밋·변환·화면 표시를 대조한다. 한 프레임에 여러 조각이 들어갈 수 있고 라이브 출력은 저널 커밋보다 먼저 보일 수도 있다. [네이티브 텍스트 전달](../../backend/tests/test_conversation_gate_native_messages.py) · [사용량과 종료 커서](../../backend/app/conversation_gate/native_stream.py) · [기존 스트림 변환](../../backend/app/conversation_gate/legacy_message.py) · [단계별 성능 측정](../../scripts/ag_ui_acceptance/evidence.py)

### 모델 사용량과 시간의 출처

사용량은 해당 모델 호출을 하나로 식별한 직접 측정값이나 그 호출에서 나온 영수증에 연결한다. 재생된 체크포인트와 기본값을 새 측정으로 더하지 않고, 메시지 ID가 같아도 하위 실행의 별도 호출은 보존한다. 압축 뒤에도 직접 측정한 값은 유지한다. 최초 토큰 지연과 생성 시간은 라이브 측정이 있는 경우만 보낸다. 이전 체크포인트에 시간이 없으면 미상으로 두며, 메시지가 처음 저장된 체크포인트가 현재 분기 끝이라고 가정하지 않는다. [측정값 연결](../../backend/app/agent_runtime/ag_ui_v1_activities.py) · [하위 실행 사용량 검증](../../backend/tests/agent_runtime/test_ag_ui_v1_usage.py) · [이전 메시지의 시간](../../frontend/src/lib/ag-ui/chat-projection.ts)

### 개인 대화와 방 구독의 경계

방의 타임라인은 방·할당 범위, 구독 실행과 커밋 커서로 관찰한다. 방의 공개 명령 키로 개인 대화 실행을 조회하면 다른 스트림을 가리킬 수 있다. 프런트엔드의 기존 import 경로는 공유 클라이언트로 재수출하되 방 클라이언트가 개인 대화 URL을 사용하지 못하도록 검사한다. 동적 ID를 포함한 경로와 방 기본 주소에 붙인 상대 경로에도 같은 규칙을 적용한다. [채팅 경로 검사](../../frontend/scripts/check-chat-contract-fixtures.mjs) · [방 구독 검증](../../scripts/rooms_contract/source_inventory_frontend.py)

### 식별자의 역할과 공개 검사

공급자가 보낸 식별자는 맡은 역할에 맞춰 검사하고, 클라이언트에 이미 전달한 식별자는 재생 시에도 같은 값으로 연결한다. 런타임 식별자에 허용되는 예외는 권한이 확인된 그래프의 값으로 제한한다. 임의의 공급자 데이터까지 같은 예외를 얻으면 공개 검사 범위가 달라질 수 있기 때문이다. [모델 출력과 식별자 검사](../../backend/app/conversation_gate/model_middleware.py)
