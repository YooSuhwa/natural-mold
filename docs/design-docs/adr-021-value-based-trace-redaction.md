# ADR-021: Value-Based Trace Redaction (값 기반 트레이스 시크릿 마스킹)

- **상태**: 제안됨 (2026-06-24)
- **DRI**: chester
- **관련**: ADR-007/009/013 (Credentials), ADR-011 (SSE Stream Resume), ADR-017 (Marketplace Resources — `redact_credential_values` 출처)
- **영역**: `app/agent_runtime/protocol_redaction.py`, `app/agent_runtime/run_secrets.py`(신규), `app/services/conversation_stream_service.py`, `app/agent_runtime/runtime_component_builder.py`, `app/agent_runtime/agent_stream_runner.py`, `app/marketplace/redaction.py`(재사용)

---

## § 맥락

`redact_protocol_data`(`protocol_redaction.py`)는 trace/persistence/SSE egress 5개 지점에서 시크릿을 가린다:

| 호출처 | 무엇을 | 노출 대상 |
|--------|--------|-----------|
| `protocol_persistence.py:23` | LangGraph 이벤트 data | DB 영속화(`message_events`) |
| `langgraph_streaming.py:189` | 동일 이벤트 | SSE 클라이언트 전송 |
| `conversation_agent_protocol_state*.py` | state snapshot(messages/values) | state API 응답 |
| `chat_service.py:491` | tool_calls | 메시지 저장 |
| `trace_debug_service.py:52` | langfuse observation 입출력 | 운영자 debug trace 화면 |

에이전트 실행 중 `{{$credentials.x}}` 보간(ADR-009)으로 도구/MCP에 주입된 API 키·헤더(Authorization/Cookie)·DSN이 tool 입출력·state에 남기 때문에, 저장/전송/노출 전에 마스킹한다.

**문제**: 현재 방식은 시크릿이 **무엇인지 모르는 채** 키 이름 휴리스틱(`SENSITIVE_PROTOCOL_KEY_RE`) + 값 모양 정규식(`_VALUE_MASK_PATTERNS`)으로 **추측**한다. 이 추측 접근은 3차례 연속 회귀했다:

1. substring 키 매칭 → over-redaction(`session_id`/`token_count`) + leak(키 없는 `Bearer`, `{name,value}` 헤더)
2. 단어 경계 전환 → ReDoS(와일드카드 겹침) + camelCase 키 누출
3. DSN 스킴 일반화 → 더 심한 ReDoS(96KB=23초) + 두문자(acronym) 키 누출

매 수정이 새 엣지를 만든다. 정규식 기반 추측의 근본적 한계다.

## § 핵심 통찰

**정답이 이미 코드베이스에 있다.** `app/marketplace/redaction.py:51`의 `redact_credential_values(text, mapped_env_vars)`는 **실제 주입된 시크릿 값을 정확히 substring 치환**한다 — min-length threshold(`_MIN_REDACT_LEN=5`), 길이 내림차순 정렬(부분 치환 방지) 포함. `skill_executor.py:202`가 이미 subprocess 출력에 사용 중인 검증된 함수다.

이 시스템은 credential 시스템을 갖고 있어 **실행 시 실제 주입되는 시크릿 값을 안다.** 추측할 필요가 없다. 유일한 공백은 "그 값 집합을 trace egress 5곳까지 전달"하는 것이다.

## § 결정

**값 기반 마스킹을 1차 방어로, 휴리스틱을 보조 fallback으로** 둔다.

1. run당 평문 시크릿 값을 수집해 run-scoped set으로 모은다.
2. ContextVar로 redaction call site까지 전파한다.
3. `redact_protocol_data`가 휴리스틱 **앞단**에서 그 값들을 정확 substring 치환한다(`redact_credential_values` 로직 재사용).
4. 실행 중 수집되지 않은 자격증명에도 제한된 패턴 검사를 적용한다. URL과 DSN에 포함된 자격증명은 아래의 보조 규칙으로 가린다.

도구 승인 화면에는 `credential_id`를 표시한다. OAuth 연결을 시작할 자격증명 리소스의 공개 식별자이므로 필드명에 `credential`이 들어가도 마스킹할 비밀값에 해당하지 않는다.

값 기반 exact-substring 치환은 단일 패스 `str.replace`라 **ReDoS가 원천적으로 불가능**하다.

## § 상세 설계

### 1. 값 수집
run당 평문 시크릿이 모이는 지점:
- **eager**(요청 진입 시): `conversation_stream_service._build_cfg`(라인 108–160) — LLM `api_key`, `tools_config[*]["credentials"]`, `mcp_transport_headers`.
- **lazy**(executor 단): `runtime_component_builder._prepare_runtime_components`(라인 576) — skill `descriptor.credential_bindings[*].decrypted`. subagent도 같은 경로.

신규 헬퍼 `collect_run_secret_values(cfg, *, extra=None) -> set[str]`로 두 지점에서 set에 union. 필터: `isinstance(str)` + `len >= 임계값`, dict/list 재귀 평탄화. `Bearer `/`Basic ` 접두를 분리한 토큰 본체도 함께 적재(접두 없이 echo되는 경우 대비).

### 2. 전파 — ContextVar
`app/agent_runtime/run_secrets.py`의 `ContextVar`에 실행 중인 작업에서 사용할 시크릿 집합을 둔다. 스트림 실행기는 에이전트를 준비하기 전에 이 값을 설정하고, 스트림이 끝나거나 예외로 중단되면 `finally`에서 이전 값으로 복원한다.

**async/streaming 경계 검증**: `emit` 클로저(`langgraph_streaming.py:176`)와 persistence 적재는 `_run_agent_stream`과 **동일 async 태스크**에서 직선 실행되므로 ContextVar가 yield를 넘어 유지된다. fire-and-forget DB write 태스크는 `copy_context()`로 set 이후 값을 복사하므로 이중 안전. subagent는 같은 run 태스크라 set 객체를 in-place union(frozenset 아님).

**기각한 대안**: `config["configurable"]` 주입(checkpointer DB로 시크릿 유출 위험 — 절대 금지), AgentConfig 명시 인자(cfg 없는 순수 함수들까지 호출 그래프 오염), thread_id 글로벌 레지스트리(메모리 누수/race).

### 3. Redaction 인터페이스
```python
def redact_protocol_data(method, data, *, redact_memory=True,
                         secret_values: Iterable[str] | None = None) -> Any
```
`secret_values=None`이면 진입부에서 ContextVar 조회 → 5개 call site **코드 변경 없이** 자동 동작(시그니처 하위호환). 값 마스킹(`_mask_known_values`)을 키 휴리스틱 앞에 적용. 길이 내림차순 + min-length 필터.

**한계(문서화)**: 인코딩/변환된 시크릿(base64/url-encode/JSON-escape/부분 노출)은 exact-match 안 됨 → 휴리스틱 fallback 유지로 보완.

### 4. Fallback 휴리스틱 축소
- **유지**: 키 기반 마스킹(`_is_sensitive_protocol_key` — 키 길이 무관, ReDoS 무관), 앵커드 값 패턴(`Bearer\s+\S+`, JWT `\beyJ...`, `sk-...`).

모델이나 외부 서비스가 돌려준 URL·DSN에 포함된 사용자명과 비밀번호는 실행에서 수집한 값이 없어도 가린다. 이 보조 규칙은 스킴의 시작 위치와 길이를 제한해 긴 일반 문자열을 반복해서 훑는 비용을 줄인다. [프로토콜 마스킹](../../backend/app/agent_runtime/protocol_redaction.py) · [URL·DSN 마스킹 검증](../../backend/tests/agent_runtime/test_protocol_redaction.py)

### 5. trace_debug_service 경로
트레이스를 나중에 열면 원래 실행의 `ContextVar`를 읽을 수 없으므로, 이벤트는 저장할 때 마스킹한다.

Langfuse SDK는 스팬 속성을 설정할 때 `mask` 콜백을 동기 호출한다. 본문 수집과 마스킹이 켜진 경우 `redact_payload`는 그 시점의 실행 컨텍스트에서 시크릿을 읽는다. 이렇게 하면 도구 준비 중에 추가한 값까지 가릴 수 있다. 민감한 필드 이름과 토큰 패턴 검사도 유지한다. 실행 컨텍스트가 없으면 이 검사들만 적용한다. 본문 수집이 꺼진 경우에는 시크릿 값과 관계없이 본문을 가린다.

## 실행 중에 추가되는 자격증명

일회 호출과 스트리밍, 예약 실행 모두 상위 에이전트에서 시작한 마스킹 집합에 하위 에이전트와 도구가 나중에 해석한 자격증명을 누적한다. 이전 집합을 덮어쓰면 위임한 도구의 출력에서 값이 노출될 수 있다. 실행 컨텍스트가 닫힌 뒤 기록하는 오류에도 같은 기준을 적용하도록 워커 구성에도 누적 값을 남긴다. 재사용하는 체크포인트에는 평문 자격증명을 저장하지 않는다. [하위 에이전트 준비](../../backend/app/agent_runtime/subagents.py) · [호출 서비스](../../backend/app/services/agent_invocation_service.py) · [값 전파 검증](../../backend/tests/agent_runtime/test_run_secrets.py)

헤더나 파라미터 쌍에서는 값과 비밀 필드만 모은다. 공통 헤더 이름이나 짧은 일반 문자열까지 모으면 무관한 대화도 사라지기 때문이다. 상태 응답과 트레이스에는 이렇게 수집한 실제 값을 먼저 적용하고 민감 필드명과 제한된 패턴 검사를 함께 쓴다. [프로토콜 데이터 마스킹](../../backend/app/agent_runtime/protocol_redaction.py) · [트레이스 마스킹](../../backend/app/observability/langfuse_redaction.py)

자격증명을 주입한 스킬의 자유 형식 출력은 실제 주입값으로 가리고 구조화된 인수에는 민감한 키 이름 검사도 적용한다. 키 이름 검사만으로는 자유 형식 출력에 섞인 값을 찾을 수 없기 때문이다. [스킬 출력 검증](../../backend/tests/test_redaction.py)

## 구조화된 데이터와 스트림 조각

프로토콜 객체는 값과 사전 키 양쪽에서 실제 비밀값을 가린다. 마스킹한 키가 서로 같아져 항목이 합쳐지더라도 원래 키를 복원할 단서는 남기지 않는다. 토큰 수나 통상적인 세션 식별자는 유지하고, 내부 채널은 런타임 상태로 확인된 구조에서만 제외한다. 사용자 JSON에 같은 이름이 있는 경우와 구별하기 위해서다. 자유 문장 안에서는 마스킹 범위를 구조 구분자까지 넓히지 않는다. [프로토콜 데이터 처리](../../backend/app/agent_runtime/protocol_redaction.py) · [키 충돌 검증](../../backend/tests/agent_runtime/test_protocol_value_masking.py)

여러 델타에 걸친 비밀값은 조각마다 독립적으로 검사하면 놓칠 수 있다. 룸 진행 표시에서는 비밀값의 일부일 수 있는 끝부분을 보류하고 완성된 필드를 다시 검사한다. 부분 출력에서는 화면에 쓰는 문자열을 마스킹하고 상태값의 타입은 유지한다. 도구 인수는 완성될 때까지 모으고, 실패 시에는 제공자의 진단 원문 대신 공개용 안내를 보낸다. 전송·저장에는 실제 기록 주체의 정책으로 검사한 결과를 사용하고, 복구할 때도 저널에 저장한 것과 같은 축약 표현을 비교한다. 이로써 미완성 도구 조각이 실행된 명령이나 확인된 결과로 취급되지 않는다. [룸 진행 표시](../../backend/app/services/room_run_progress_source.py) · [도구 호출 변환](../../backend/app/agent_runtime/ag_ui_v1_calls.py) · [저널 발행](../../backend/app/agent_runtime/langgraph_event_delivery.py)

## 보호 대화의 진단과 복구 감사

대화 이력에는 현재 규칙을 끈 뒤에도 이전에 거절한 입력이 남을 수 있다. 보호 실행은 원문을 먼저 받는 SDK 추적과 상속된 그래프 추적을 끄고 요청별 로그 필터를 적용한다. 전역 디버그 출력이 활성화된 워커에서는 이 실행을 받지 않는다. 운영 추적에는 범위 식별자·측정값을 쓰고 자유 입력 이름이나 본문을 전달하지 않는다. 과거 상태를 담을 수 있는 트레이스는 공개 응답에서 보류하며, 이 판단은 서버 내부에 둔다. [진단 제어](../../backend/app/observability/conversation_privacy.py) · [외부 트레이스 구성](../../backend/app/observability/langfuse.py) · [응답 스키마](../../backend/app/schemas/conversation.py)

외부 트레이스 연계 값과 복구 식별자는 인증된 운영 진단에 한정하고 대상 리소스가 사라져도 그 공개 등급을 유지한다. 모델 연결 경로는 다이제스트로 구별하고 룸에는 정해진 연결 오류만 보낸다. MCP 인증 오류를 전달할 때도 요청 URL을 담을 수 있는 원래 예외를 연결하지 않는다. [이벤트 모델](../../backend/app/models/message_event.py) · [모델 연결](../../backend/app/agent_runtime/room_model_connections.py) · [MCP 오류 변환](../../backend/app/agent_runtime/mcp_cache.py)

복구 감사는 실행, 세대와 영수증 상태만으로 인수 여부를 확인한다. 외부 효과의 입력이나 결과를 가져올 필요가 없다. 회사에 공개하는 민감 탐지 내역에는 허용한 범주의 집계 건수만 남긴다. [복구 감사](../../backend/app/services/conversation_run_recovery.py) · [감사 응답](../../backend/app/services/audit_service.py)

## 과거 이력과 수신자별 재조회

과거 이력을 읽을 때는 당시 실행 컨텍스트가 없으므로 현재 열람자가 쓸 수 있는 자격증명을 출처별로 다시 모은다. 저장된 읽기 전용 값으로 조회해 토큰 갱신을 일으키지 않고 한 출처가 실패해도 나머지 값은 적용한다. 룸의 공유 타임라인은 수신자별로 다시 가리고, 위젯 결과는 발행할 때와 다시 열 때 현재 자격증명과 전송 헤더에 맞춰 크기 제한과 마스킹을 적용한다. 화면의 출력 정책 버전이 바뀌면 현재 열려 있지 않은 탐색 목록도 갱신한다. 캐시된 제목이 현재 화면에도 표시될 수 있기 때문이다. [이력 자격증명 조회](../../backend/app/services/chat/secrets.py) · [룸 결과 검증](../../backend/tests/rooms/test_room_run_result_source.py) · [위젯 읽기](../../backend/app/services/mcp_apps_service.py) · [대화 화면](../../frontend/src/components/chat/ag-ui-runtime-section.tsx)

Office 작업 이력은 저널에서 도구 이름과 식별자를 읽고, 인수와 응답은 해당 실행의 보호된 체크포인트에서 확인한다. 보관된 대화 발췌를 공개할 때는 소유자 저장소, 원래 브랜치의 체크포인트, 전체 보관본의 일치 여부를 확인한다. 어시스턴트 답변에는 기록 시점의 공개 텍스트를 사용한다. 옮겨 적은 참조나 나중에 편집한 Markdown만으로는 원본을 증명할 수 없다. 당시 자격증명을 복구할 수 없는 일괄 정리에는 패턴 검사만 적용하고 드라이런 예시에는 후보 길이만 기록한다. [Office 이력](../../backend/app/services/office_work_record.py) · [보관본 검증](../../backend/tests/test_conversation_history_evidence.py) · [이전 이벤트 정리](../../backend/scripts/backfill_message_event_redaction.py)

## 거절된 입력과 기억 검색

거절된 입력은 미리보기와 파생 사본에서 가린다. 제공자가 별도로 직렬화해 둔 도구 인수까지 포함하되, 요청에 임시로 덧붙인 첨부 본문이 저장 이력으로 복사되지 않도록 저장 메시지의 해당 항목만 갱신한다. 원 요청의 HMAC은 남겨 재시도 충돌을 판별하고, 재개 요청은 원 요청의 실행을 따라간다. [거절된 입력 처리](../../backend/app/services/conversation_run_delivery.py) · [저장 이력 검증](../../backend/tests/test_guardrail_blocked_turns.py)

기억 검색어를 외부 임베딩 서비스에 보내기 전에 비밀값을 가린다. 검색된 기억을 프롬프트에 넣을 때는 기억 블록의 구분 문자를 치환해 저장된 문장이 데이터 블록을 닫지 못하도록 한다. [기억 검색](../../backend/app/services/memory_recall.py)

## 한국어 개인정보 탐지와 복원

대화의 기존 가명 대응표를 불러오지 못해도 이번 실행은 메모리에서 가명화를 계속한다. 새 대응 관계를 DB에 저장하지 못하면 다음 실행에서 같은 가명을 다시 쓴다고 보장할 수 없다. [가명 대응표 읽기·저장](../../backend/app/guardrails/pseudonyms.py)

기본 탐지기가 의미 검증에서 제외하는 문자열 중에도 보호해야 할 주민등록번호 형태가 있어 별도 형식 규칙을 함께 적용하고 겹친 구간은 합친다. 외부 탐지 서비스의 요청 한도는 직렬화한 UTF-8 바이트로 계산하고 단독으로도 한도를 넘는 문장은 로컬 규칙으로 검사한다. 한국어 이름을 가명에서 복원할 때는 성만 있는 표현으로 사람을 특정하지 않는다. 일상어로 읽힐 이름도 가명 후보에서 제외해 평범한 문장을 실제 이름으로 바꾸는 일을 막는다. [탐지 구간 검증](../../backend/tests/test_guardrail_detectors.py) · [요청 크기 검증](../../backend/tests/test_guardrail_model_pack.py) · [이름 복원 검증](../../backend/tests/test_guardrail_natural_pseudonyms.py)

## § 점진 롤아웃 (no big-bang)

| 단계 | 내용 | done-when |
|------|------|-----------|
| M0 | `run_secrets.py`(ContextVar+헬퍼) + set/reset 배선. redaction 동작 불변(휴리스틱 100% 유지) | 기존 테스트 그린, 회귀 0 |
| M1 | `redact_protocol_data`에 값 마스킹 레이어 추가(휴리스틱 앞). ContextVar 비면 no-op | 값 기반/휴리스틱 둘 다 테스트 통과(중첩 방어) |
| M2 | 외부 URL·DSN 자격증명에 스킴 길이를 제한한 보조 규칙 적용 | 회귀 가드 통과 |
| M3 | Langfuse 스팬 기록 시 실행별 시크릿 마스킹 | 실행 컨텍스트 유무와 본문 수집 설정별 결과를 `test_langfuse_observability.py`에서 검증 |

각 단계 독립 PR, 휴리스틱은 M2까지 살아있어 값 기반 공백을 보호.

## § 영향
- **DB 마이그레이션 없음** (런타임 동작 변경만).
- 시그니처 하위호환(keyword-only optional) → 5개 call site 무수정.
- M1 이후 새 `message_events`가 더 깨끗. 기존 저장 데이터는 불변(백필은 Open Question).
- ContextVar 미설정(단위 테스트/트리거 모드)에선 값 마스킹 skip + 휴리스틱만 → 기존 테스트 그린.

## § Open Questions (결정 필요)

1. **min-length/엔트로피 임계값**: 짧은 패스워드(`hunter2` 7자)까지 잡으려면 임계를 낮춰야 하나 일반 텍스트 과잉 마스킹 위험↑. 5자(현 marketplace) vs 8~12자+엔트로피(`secret_scan._is_opaque_secret_run` 재사용).
2. **인코딩 변형 시크릿**: url-quote/base64/JSON-escape 변형본을 수집 set에 함께 적재할지(커버리지↑/메모리·성능↓). 1차는 raw만 권장.
3. **과거 저장 데이터 백필**: 기존 `message_events` 잠재 누출 — 이번 범위 포함 vs 별도 태스크.
