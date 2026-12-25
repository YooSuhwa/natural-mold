# ADR-014: Chat Model Factory — Provider Quirks 분리 (Strategy 패턴 도입)

- **상태**: 승인됨 (2026-05-08)
- **DRI**: 피차이 (System Architect)
- **관련**: PR #139 (chat runtime 회귀 일괄 fix), HANDOFF follow-up #1 + #5
- **영역**: `app/agent_runtime/model_factory.py`, `app/services/model_test.py`

---

## § 맥락

PR #139 회귀 추적에서 드러난 두 갈래의 누적 부채:

1. **GPT-5 family 처리 중복** — `create_chat_model` (런타임) + `_completion_token_cap_kw` (test 표면) 양쪽에 동일한 quirk 분기 (`max_tokens` 거부 → `max_completion_tokens` top-level forward + `temperature` drop) 가 별도 구현. PR #139 에서 한쪽만 고쳐 wire mismatch 회귀 1회 발생 (#137 → #138 → #139 연쇄).
2. **`model_test.py` 의 사일로 사본** — `_is_gpt5_family` / `_GPT5_FAMILY_PREFIXES` 가 `model_factory.py` 와 별도 정의. raw curl 표면(`/api/models/{id}/test/raw`)이 실제 wire 와 drift 가능.

`create_chat_model` 의 본문은 6개 quirk 가 한 함수에 누적되어 있다:
- env-fallback 키 해석
- explicit base_url vs canonical pin
- temperature/top_p/max_tokens 옵션 매핑
- Anthropic temperature+top_p 동시 거부
- GPT-5 family `max_completion_tokens` + temperature drop
- ChatOpenAI 전용 SSL trust store 주입

신규 provider quirk (예: Gemini reasoning, Anthropic thinking) 추가 시 함수가 더 길어지고 test path 와 sync 가 끊길 위험 누적.

---

## § 결정

### 결정 1: kwargs in-place 변형 helper 4개로 분리

|Helper|책임|호출 경로|
|---|---|---|
|`_apply_sampling_support`|모델이 받지 않는 temperature, top_p drop (`supports_temperature`, `supports_top_p`)|양쪽|
|`_apply_gpt5_quirks`|max_tokens→max_completion_tokens, temperature drop, default cap 주입|`create_chat_model`(default=4096), `create_chat_model_for_test`(default=200)|
|`_apply_openai_compatible_base_url`|`base_url` 미지정 시 provider canonical pin|양쪽|
|`_apply_openai_ssl_clients`|`ChatOpenAI` 계열만 truststore SSL 주입|양쪽|

**대안 검토**: provider 별 클래스 (e.g. `OpenAIQuirks`, `AnthropicQuirks`) 도 검토했으나 quirk 가 cross-cutting (GPT-5 가 OpenAI 의 sub-family) 이고 호출 측이 두 곳뿐이라 함수형이 이득. 향후 quirk 가 늘면 클래스로 승격 가능.

### 결정 2: `is_gpt5_family` 공개 — 단일 진실 공급원

`_is_gpt5_family` (private) → `is_gpt5_family` (public). `model_test.py` 가 자체 사본 대신 `from app.agent_runtime.model_factory import is_gpt5_family` 로 import 한다.

`_GPT5_FAMILY_PREFIXES` 는 함수 내부 구현 상수로 유지 (외부에서 참조하지 않음).

### 결정 3: `_completion_token_cap_kw` 제거

`_apply_gpt5_quirks(completion_token_default=...)` 가 동일 책임을 흡수. `create_chat_model_for_test` 는 호출 시 `default=TEST_COMPLETION_TOKEN_CAP=200` 을 주입.

### 결정 4: 공개 API 불변

- `create_chat_model(provider, model_name, api_key, base_url, **extra)` — 시그니처 유지
- `create_chat_model_for_test(...)` — 시그니처 유지
- `create_chat_model_with_fallback(...)` — 시그니처 유지
- `TEST_COMPLETION_TOKEN_CAP` (PR #138 에서 public 화) — 유지
- `_TEST_COMPLETION_TOKEN_CAP` alias — 유지 (backward compat)

---

## § 결과

**긍정**:
- GPT-5 quirk 단일 구현 → wire mismatch 회귀 차단
- `model_test.py` 가 런타임과 동일 함수로 family 판정 → raw curl drift 0
- 새 provider quirk 추가 시 helper 한 개 추가만 필요 (open/closed)

**부정 / 제약**:
- 함수 호출 1단 추가 (마이크로 비용 무시)
- helper 4개로 책임 분리되어 짧은 호출 chain 추적 필요 — 책임명이 명시적이라 가독성 손해 < 가독성 이득

**불변**:
- 외부에서 import 하는 모든 심볼 (`PROVIDER_API_KEY_MAP`, `PROVIDER_MAP`, `TEST_COMPLETION_TOKEN_CAP`, `sync_env_fallback_from_credentials`, `env_provider_keys`, `create_chat_model*`) 시그니처/이름 유지
- 기존 test 자산 (`tests/test_model_factory.py:188~270` GPT-5/base_url 가드) 변경 없이 통과해야 함

---

## § 검증

- `tests/test_model_factory.py` — GPT-5 가드 + base_url pin 가드 통과
- `tests/test_credentials_llm_sync.py` — `_ENV_FALLBACK` 동기화 미영향 확인
- `tests/test_model_fallback.py` — `create_chat_model_with_fallback` 체인 미영향 확인
- pyright 0/0, ruff clean

## § 후속

- ADR-015 후보: provider quirk 가 5개 이상 누적되면 strategy 클래스로 승격
- `model_test.py:_provider_wire_shape` 도 helper 호출 패턴으로 정렬 (별도 PR — scope 외)

## 모델 호출마다 확인할 계정과 목적지

에이전트에 연결된 키는 지정된 공급자와 주소에만 사용한다. 미들웨어의 모델 설정도 인증된 모델 경로로 해석해야 SDK의 환경 키로 요청이 나가는 일을 막을 수 있다. 첨부 이미지 설명은 별도의 유료 호출이므로 모델·자격증명·첨부 접근을 다시 확인한 뒤 그 호출에 사용할 키를 연다. 공식 키는 공식 주소로만 보내고, 호환 서비스는 자격증명에 연결된 주소를 사용한다. [미들웨어 설정](../../backend/app/agent_runtime/middleware_registry.py) · [그래프 준비](../../backend/app/agent_runtime/runtime_preparation.py) · [이미지 설명 호출](../../backend/app/services/chat/image_description_provider.py)

## 모델별 입력 창과 추론 토큰

입력 창의 기준은 등록된 모델의 `context_window`다. 작성 화면의 사용량과 그래프의 요약 시점이 같은 한도를 따르도록 모델 프로필에 주입하고, 클라이언트 캐시에도 이 값을 포함한다. 기존 모델의 값을 보충할 때는 비어 있는 행만 채워 운영자가 정한 한도를 보존한다.

내부 추론에 토큰을 쓰는 모델은 응답이 성공해도 화면에 표시할 텍스트가 없을 수 있다. 연결 검사와 실제 대화에서 각각 사용할 기본 출력 예산을 정하고, 해당 OpenAI 모델에는 SDK가 전송하는 최상위 `max_completion_tokens` 인자로 한도를 전달한다. [입력 창과 캐시](../../backend/app/agent_runtime/model_client_cache.py) · [기본 모델 한도](../../backend/app/seed/default_models.py) · [기존 행 보충](../../backend/app/main.py) · [출력 예산 검증](../../backend/tests/test_model_factory.py)

## 스트림을 다시 보내는 조건

일시적인 전송·공급자 오류만 저장된 순서대로 다음 후보에 넘긴다. 후보가 없거나 코드 자체의 오류라면 원래 실패를 전달한다. 직접 스트리밍할 때는 SDK별 전송을 한 번으로 제한하고, 비동기 재시도 계층에서 아직 출력이 노출되지 않았는지와 실행 권한·예산·목적지를 다시 확인한다. 동기 호출은 한 번만 보내고, 자식 모델의 실패로 이미 도구를 호출했을 수 있는 위임 작업 전체를 다시 시작하지 않는다.

열린 스트림 안에서 게이트웨이가 보낸 오류는 알려진 형식과 일관된 상태 정보가 모두 맞아야 재전송 대상으로 인정한다. 다른 공급자로 넘어간 뒤에도 그 주소의 허용 여부를 별도로 확인한다. 비교에 쓰는 최초 목적지는 클라이언트 내부에만 두어 추적 메타데이터와 직렬화 결과에 나타나지 않게 한다. [대체 후보](../../backend/app/agent_runtime/model_fallback_factory.py) · [전송 횟수 검증](../../backend/tests/agent_runtime/test_direct_stream_retry.py) · [오류 판정](../../backend/tests/test_chat_gateway_retry_frames.py) · [목적지 검증](../../backend/tests/test_chat_gateway_retry_origins.py)

## 공급자가 요청을 거절한 뒤의 처리

공급자의 정책 거절은 빈 응답과 일시 장애보다 먼저 판정한다. 회사가 허용한 예외에 한해서만 후보의 실제 공급자를 확인하고 다시 보낸다. 거절이 남으면 안내 메시지로 마친다. 자식 호출의 거절은 위임 경계에서 처리해 부모 그래프에는 대응하는 도구 결과가 남는다. 도구 응답 뒤에 일어난 거절은 사용자의 원문만 원인으로 지목할 수 없다. 이후 모델 요청에서 해당 턴의 민감한 내용을 가리되 도구 호출과 응답의 짝은 유지한다. [거절 정책](../../backend/app/agent_runtime/runtime/model_refusal.py) · [자식 도구 처리](../../backend/app/agent_runtime/prepared_task_tool_handler.py) · [거절 후 대화 기록](../../backend/tests/test_model_refusal.py)

## 대화 단위 프롬프트 캐시

공식 OpenAI 채팅의 프롬프트 캐시는 회사가 선택한 조직에서 사용한다. 회사가 목록을 설정하기 전에는 설치 기본값을 따른다. 워커들이 같은 대화에 같은 라우팅 키를 쓰도록 활성 키와 회사·조직·대화 식별자로 계산한다. 활성 키를 교체하면 새 라우팅 키가 생긴다. 실행이 끝나면 스코프가 가진 값을 지워 오래 살아 있는 자식 태스크에도 남지 않게 한다. [대화별 라우팅](../../backend/app/agent_runtime/openai_prompt_cache.py) · [회사 설정](../../backend/app/services/tenants/prompt_cache.py)
