# LangChain 1.7·Deep Agents 0.7.56·LangGraph 1.3 상향 근거

> 작성: 2026-12-26. 기준 커밋 a394717d7. 도구 검색(`ToolSearchMiddleware`의 dispatch 방식)에 LangChain 1.6 이상이 필요해 함께 올린다.

## 1. 함께 올린 패키지

| 패키지 | 이전 | 이후 |
|---|---|---|
| langchain | 1.5.2 | 1.7.1 |
| langchain-core | 1.8.5 | 1.9.6 |
| deepagents | 0.7.43 | 0.7.56 |
| langgraph | 1.2.24 | 1.3.6 |
| langgraph-prebuilt | 1.1.3 | 1.2.0 |
| langgraph-checkpoint | 4.3.1 | 4.4.2 |
| langchain-anthropic | 1.7.13 | 1.9.3 |
| langchain-google-genai (google-genai) | 4.5.3 (3.6.1) | 4.6.1 (3.12.0) |
| openai, langchain-openai | 2.30.0, 1.2.1 | 그대로. 3.x는 따로 올린다 |

- `meteorjson` 3.13.0이 새로 들어온다. `langgraph-sdk`와 `langsmith`가 요구하는 orjson 포크다. 만든 곳(Trail of Bits)이 밝힌 유지 기간은 2027-05-31까지다.
- LangChain 1.8은 `internal_call_metadata`를, LangGraph 1.4는 채팅이 쓰는 이벤트 스트림(v3)을 없앤다. 그래서 상한을 `langchain<1.8`, `langgraph<1.4`로 둔다. 상한을 풀기 전에 채팅 스트림을 새 방식으로 옮긴다.

## 2. 바뀐 동작과 처리

| 항목 | 라이브러리의 변화 | 몰디의 처리 | 확인하는 시험 |
|---|---|---|---|
| 요약 기본값 | 시작 기준과 남기는 양이 바뀌고, 요약 요청이 에이전트의 모델 호출 경로를 탄다. 그대로 두면 요약이 답변처럼 나오고 압축 표시가 끝나지 않는다 | `summarization_defaults.py`에 이전 값을 적고 `reuse_agent_prompt=False`로 둔다 | `test_summarization_defaults.py`, `test_langgraph_streaming_compaction.py` |
| 요약 보관 파일 | 세션 id를 구하는 함수와 저장 함수의 인자가 바뀌어 몰디의 재정의가 불리지 않는다 | 새 함수를 재정의하고 `create` 인자를 받는다 | 보관 요약 시험 |
| 메시지 id | id가 없는 메시지에 `lc_<uuid4>`를 붙인다. 숫자 배열이 전화번호나 카드번호로 읽혀 도구 결과의 2.7%(2만 건 중 546건)가 막힌다 | `message_ids.py`가 접두사를 떼고 판정한다. 막히는 비율은 0% | `test_message_ids.py` |
| Anthropic 스트림 | 120초 동안 조용하면 끊는다 | OpenAI와 같은 600초로 두고 `MODEL_TIMEOUT`으로 안내한다 | `test_stream_error_messages.py` |
| Google 클라이언트 | LangChain이 클라이언트를 따로 정리하고, 일부 모델은 Interactions API로 자체 HTTP 연결을 연다 | 정리는 lease 한 곳에서 하고 Interactions API는 쓰지 않는다 | `test_lease_provider_transports.py` |
| 예전 PII 미들웨어의 응답 검사 | 검사를 마친 답변을 한 번에 보낸다. 이전에는 조각으로 보냈다 | 그대로 받는다. 화면과 방에 도착하는 문장은 같다 | `test_checked_reply_delivery.py` |
| `grep` 도구 | 대소문자를 무시하는 인자가 생겼다 | 몰디 파일 계층은 받지 않는다. 라이브러리가 이 인자를 모델에게 보여 주지 않으므로 도구 정의는 그대로다 | 파일 계층 시험 |
| 제외 미들웨어 검사 | 첫 인자가 `profile`에서 `excluded`로 바뀌었다 | 호출부를 맞춘다 | `test_deepagents_private_boundary.py` |

## 3. 체크포인트

PostgreSQL에 저장한 대화를 네 방향으로 이어서 실행했다. 승인 대기 다섯 가지(승인, 거절, 수정, 두 건 동시, 하위 에이전트), 도구 실행 뒤 중단, 압축 뒤 이어 가기를 넣었다.

| 만든 버전 → 이어 간 버전 | 결과 |
|---|---|
| 이전 → 이전 | 통과 |
| 이전 → 이후 | 통과 |
| 이후 → 이후 | 통과 |
| 이후 → 이전 | 통과. 메시지 id 인식(아래)을 먼저 넣어야 한다 |

`tests/agent_runtime/test_saved_approval_resume.py`는 이전 버전이 저장한 두 대화에서 승인, 거절, 금액 수정 후 승인을 각각 시험한다. `fixtures/saved_approval_deepagents_0_7_43.json`은 첫 결제 승인에서 멈췄다. `fixtures/saved_approval_after_deposit_deepagents_0_7_43.json`은 계약금 3원을 결제하고 잔금 7원의 승인을 기다린다. 어떻게 답하든 계약금은 다시 청구되지 않고, 계약금 결제 결과와 메시지 ID가 그대로 남아야 한다. 두 시험 모두 가상 결제 도구를 쓴다.

다음에 라이브러리를 올릴 때는 올리기 전에 `backend`에서 `python -m tests.agent_runtime.saved_approval tests/agent_runtime/fixtures/saved_approval_after_deposit_<버전>.json`을 실행한다.

## 4. 넣는 순서와 되돌리기

이전 코드는 `lc_<uuid4>`를 모른다. 이후 버전이 저장한 도구 결과를 읽으면 2.7%를 전화번호나 카드번호로 보고 막는다. 두 버전이 함께 돌거나 되돌렸을 때 생기는 일이다.

1. 메시지 id 인식(`message_ids.py`와 이를 쓰는 파일)을 먼저 넣는다. 이전 라이브러리에서도 그대로 돈다. 막히는 비율은 0%이고 게이트·가드레일 시험이 통과한다.
2. 라이브러리와 나머지 수정을 넣는다.
3. 문제가 생기면 2만 되돌린다. 1은 남긴다.

## 5. PostgreSQL 체크포인트 어댑터 3.3.0 재검증 (2026-12-27)

`langgraph-checkpoint-postgres`를 3.1.2에서 3.3.0으로 올려 어댑터의 `orjson` 의존성을 없앴다. 3.3.0은 이미 설치된 `meteorjson` 3.13.0을 쓴다. 어댑터만 바꾼 두 환경에서 `langgraph-checkpoint` 4.4.2와 나머지 라이브러리를 그대로 유지했다. 두 버전의 DB 마이그레이션 10개는 동일했다.

- 2절의 요약·보관, 메시지 ID, 스트림, 모델 연결, 응답 전달, 파일 검색, 미들웨어 검사와 대화 복구·승인·정산 시험 591건이 통과했다. 여기에는 3절의 기존 결제 대화 두 건을 각각 승인·거절·수정한 시험 6건이 포함된다.
- 3.1.2 환경에서 계약금 3원을 가상 결제한 대화를 새로 저장했다. 3.3.0에서 잔금 7원 승인, 거절, 5원으로 수정 후 승인을 각각 재개했다. 세 경우 모두 계약금이 다시 청구되지 않았고 기존 영수증과 메시지 ID가 유지됐다.
- 별도 PostgreSQL 16.15에서 3.1.2와 3.3.0의 저장·재개 조합 네 가지를 서로 다른 프로세스로 시험했다. 각 조합에서 3절의 일곱 흐름이 모두 통과했다. 작업자 재시작 후 처리한 요청과 준비만 한 요청을 구분하는 통합 시험도 통과했다.
- `test_agent_library_versions.py`는 변경 전에 이 어댑터 버전 한 건만 실패했다. 기대값을 3.3.0으로 갱신한 뒤 13건 모두 통과했다.
