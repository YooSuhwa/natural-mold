# OpenAI SDK 3·langchain-openai 1.8·Deep Agents 0.7.58 상향 근거

> 작성: 2026-12-29. 기준 커밋 b675483d2. [지난 상향](deepagents-0.7.56-upgrade-evidence.md)에서 따로 올리기로 한 OpenAI 묶음과 그 뒤에 나온 새 버전을 함께 올린다.

## 1. 올린 패키지

| 패키지 | 이전 | 이후 |
|---|---|---|
| openai | 2.30.0 | 3.76.1 |
| langchain-openai | 1.2.1 | 1.8.11 |
| langchain-core | 1.9.6 | 1.9.8 |
| deepagents | 0.7.56 | 0.7.58 |
| langchain-community | 0.4.1 | 0.4.2 |
| langchain-classic, langchain-text-splitters(간접) | 1.0.8, 1.1.2 | 1.1.0, 1.2.0 |
| @langchain/core | 1.1.49 | 제거 |
| @langchain/react | 1.0.35 | 제거 |

- `langchain`(1.7.1)과 `langgraph`(1.3.6)는 이미 최신이다. 상한 `langchain<1.8`, `langgraph<1.4`는 지난 상향과 같은 이유로 둔다.
- `openai` 3은 `httpx` 대신 `httpx2`를 쓴다. Anthropic과 같다. Google만 `httpx`를 쓴다.

## 2. 바뀐 동작과 처리

| 항목 | 라이브러리의 변화 | 몰디의 처리 | 확인하는 시험 |
|---|---|---|---|
| 모델 연결 | SDK가 `httpx2` 클라이언트만 받는다 | `outbound_model_http_clients`가 같은 인증서, 프록시와 목적지 검사를 붙여 만든다. 직접 만드는 코드를 막는 검사도 `httpx2`까지 본다 | `test_f11_ssrf_pinning.py`, `test_f11_migration_and_ratchet.py` |
| 다음 주소로 다시 연결 | 연결 실패가 `httpcore2`의 오류로 온다 | 두 라이브러리의 연결 오류를 모두 다음 주소로 넘긴다 | `test_a_model_connection_tries_the_next_checked_address` |
| 주소의 자료형 | 클라이언트의 주소가 `httpx2.URL`이다. 그대로 두면 대화별 프롬프트 캐시와 게이트웨이 스트림 재시도가 오류 없이 꺼진다 | 두 자료형을 모두 읽는다 | `test_openai_prompt_cache.py`, `test_chat_gateway_retry_origins.py` |
| 오류 문장 | `code`와 `type`이 빠지고 `message`만 남는다. 잔액 부족이 요청 과다로, 문맥 초과가 잘못된 요청으로 분류된다 | `provider_error_text`가 응답 본문까지 읽는다 | `tests/llm_gateway`, `test_openai_sdk_errors.py` |
| 문맥 초과 뒤 자동 요약 | LangChain이 오류 문장에서 코드를 찾으므로 요약하고 다시 묻는 동작이 꺼진다 | `GatewayChatOpenAI`가 코드로 판단해 `OpenAIContextOverflowError`를 낸다 | `test_a_prompt_over_the_limit_lets_the_agent_summarize` |
| 호출 주소 | `gpt-5.6-sol`과 도구를 쓰는 `gpt-6` 계열을 `/responses`로 보낸다 | OpenAI의 주소에서는 따른다. 다른 주소는 `/responses`가 없을 수 있어 `/chat/completions`를 유지한다 | `test_a_gateway_is_asked_where_it_is_known_to_answer` |
| Responses의 종료 이유 | `finish_reason`이 `completed`로 온다. 끝난 유료 평가 답변을 끝나지 않은 것으로 보고 버린다 | `status`와 함께 `completed`이면 끝난 답변으로 받는다 | `test_answer_termination.py` |
| Responses 스트림의 서버 오류 | `langchain_openai`의 오류로 온다 | 모델 서버 문제로 안내한다 | `test_stream_error_messages.py` |
| 캐시에 쓴 토큰 | OpenAI의 `cache_write_tokens`를 보고한다 | 등록된 캐시 쓰기 단가로 계산한다. 단가가 없으면 전과 같이 입력 단가를 쓴다 | `tests/llm_gateway` |
| 모델 정보 | `gpt-5`, `gpt-5-mini`, `o3`, `o4-mini` 등 지난 모델의 문맥 길이가 빠졌다 | 등록한 모델의 문맥 길이를 쓴다. 비어 있으면 요약은 170,000토큰에서 시작한다 | `test_summarization_defaults.py` |
| 프롬프트 캐시 미들웨어 | Deep Agents가 네 제공자용을 항상 붙인다. OpenAI용은 LangSmith 게이트웨이에서만 키를 만든다 | 몰디의 대화별 키를 그대로 쓴다 | `test_root_stack_slots.py`, `test_openai_prompt_cache.py` |
| 파일 이름 검색 | `*.env`가 `.env`를 찾지 않는다. `/**/`로 끝나는 권한 패턴의 해석이 바뀌었다 | 몰디의 권한 패턴은 `경로`, `경로/`, `경로/**`만 쓰므로 결과가 같다 | 파일 권한 시험 |
| 대소문자를 무시하는 파일 검색 | Deep Agents의 `grep`에 `ignore_case`가 생겼다 | 몰디의 저장소가 받지 않으므로 모델에게 이 옵션이 보이지 않고, 전과 같이 대소문자를 구분한다. 실행할 때 경고 기록이 한 번 남는다 | 없음(새 기능을 쓰지 않음) |
| dict로 저장한 메시지 | 사용량과 잘못된 도구 호출이 제자리로 돌아온다. 전에는 `additional_kwargs`에 섞였다 | 그대로 받는다. 비용은 호출 영수증으로, 복구 집계는 그 실행이 만든 답변으로만 센다 | 대화 복구 시험 |

## 3. 화면에서 뺀 LangChain 패키지

대화 화면은 AG-UI 기록으로 그린다. `@langchain/react`의 스트림 훅과 LangChain 메시지로 승인 카드를 만드는 함수는 테스트에서만 불렸지만, 이 패키지들이 로그인을 포함한 모든 화면에 실렸다. 최신 버전(`@langchain/core` 1.5.7, `@langchain/react` 2.1.1)으로 올려 보니 `langsmith` 0.16이 선택 패키지 `ws`를 찾아 모든 화면이 500으로 끝났고, `ws`를 설치하면 더 커졌다. 그래서 올리지 않고 뺐다.

- 하위 에이전트 정보의 자료형은 `AgUiSubagentSnapshot`이 직접 정한다. 카드, 팀 줄과 오른쪽 패널은 이 정보만 그린다.
- 권한을 잃으면 하위 작업의 내용이 사라지는지는 `child-task-stream-identity.test.tsx`와 `agui-subagent-presentation.test.tsx`가 확인한다.
- `bun run lint:chat-contract`가 `@langchain/`으로 시작하는 패키지를 다시 가져오면 막는다.

배포 빌드에서 화면을 처음 열 때 받는 자바스크립트를 gzip으로 쟀다. 전은 최신 버전으로 올리고 `ws`를 설치한 상태다. 80개 화면이 모두 약 160KB 줄었다.

| 화면 | 전 | 후 |
|---|---|---|
| 로그인 | 1,557KB | 1,397KB |
| 에이전트 목록 | 1,562KB | 1,399KB |
| 대화 | 1,585KB | 1,426KB |

## 4. 저장된 대화

`fixtures/saved_approval_after_deposit_deepagents_0_7_56.json`은 올리기 전 버전으로 계약금 3원을 가상 결제하고 잔금 7원의 승인을 기다리는 대화다. `test_saved_approval_resume.py`가 새 버전에서 승인, 거절, 금액 수정 후 승인을 각각 이어서 실행한다. 계약금은 다시 청구되지 않아야 한다.

다음에 라이브러리를 올릴 때는 올리기 전에 `backend`에서 `python -m tests.agent_runtime.saved_approval tests/agent_runtime/fixtures/saved_approval_after_deposit_<버전>.json`을 실행한다.

## 5. 실제 서버와 문서 엔진으로 확인한 범위

- **OpenAI 직접 연결:** 2026-12-30에 `api.openai.com`으로 짧게 호출했다. 대화용 모델의 두 경로(`create_chat_model`, `create_lease_chat_model`)에서 답변, 스트리밍, 토큰 사용량과 도구 호출 왕복이 맞았다. `gpt-5.4-nano`는 `/chat/completions`로, `gpt-5.6-sol`과 도구를 쓰는 `gpt-6-luna`는 `/responses`로 갔다. 문맥 길이를 넘긴 요청은 두 주소 모두 `OpenAIContextOverflowError`가 됐고, 대화별 캐시 키를 보낸 요청은 두 번째부터 캐시를 읽었다. `_prepare_agent`로 조립한 에이전트도 두 주소에서 도구를 쓰고 답을 마쳤다. 임베딩, 거절된 키와 없는 모델의 안내도 확인했다. 격리한 앱의 화면에서는 틀린 키로 연결을 등록해 거절 안내를 보고, 그 연결의 값을 바르게 바꾼 뒤 `다시 시도`로 답을 받았다. 도구 호출, 새로 고침 뒤의 대화와 `/responses` 모델의 대화도 확인했다. 잔액 부족 오류는 실제 서버로 확인하지 않았다.
- **문서 편집과 변환:** Office, 한글, 인쇄 엔진 이미지를 지정해 백엔드 문서 시험 153건과 문서 E2E 14건을 돌렸다. 백엔드는 모두 통과했고 E2E는 13건이 통과했다. 남은 1건은 `verified-document` 스킬이 실행 계획에서 `scope_changed`로 막히는 문제이고, 올리기 전 커밋에서도 똑같이 실패한다.

## 6. 되돌리는 순서

1. `backend/pyproject.toml`, `backend/uv.lock`과 이 상향의 백엔드 코드를 함께 되돌린다. `httpx2` 연결은 `openai` 2에서 쓸 수 없다.
2. 화면 변경은 `frontend/`와 `bun.lock`을 함께 되돌린다. 백엔드와 따로 되돌려도 된다.
3. 저장된 대화는 그대로 둔다. 새 버전에서 저장한 승인 대기 대화를 이전 버전에서 승인, 거절, 금액 수정 후 승인으로 각각 이어서 실행했고 계약금은 다시 청구되지 않았다.
