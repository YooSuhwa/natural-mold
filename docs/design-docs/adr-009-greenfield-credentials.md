# ADR-009: Credential / Tools / Skills 그린필드 리라이트

**상태**: Accepted
**날짜**: 2026-04-29
**결정자**: 사티아 (PO), 피차이 (아키텍처 DRI)
**관련**: ADR-007 (credentials field_keys), ADR-008 (Connection entity)

---

## Context

`Credential` / `Connection` / `Tools` / `Skills` 시스템은 ADR-007 ~ ADR-008과 M6 ~ M11 마이그레이션으로 누적 진화해왔다. 결과:

1. **이원화**: Credential과 Connection이 분리되어 N:1 관계, 도구 인증 경로가 PREBUILT/CUSTOM/MCP/BUILTIN 4분류로 분기됨.
2. **인증 해석 복잡도**: `chat_service.build_tools_config()` (L369-462)에 `_resolve_prebuilt_auth`, `_resolve_custom_auth`, `_gate_connection_active`, `_gate_connection_credential` 등 분기가 누적.
3. **마이그레이션 누적**: `m11_custom_credential_migration`이 `tool.credential_id` → `tool.connection_id`로 옮겼지만, 기존 컬럼 잔존, downgrade 복잡.
4. **OAuth/Vault/키 로테이션 부재**: 자동 OAuth refresh, 외부 시크릿 저장소(Vault), 다중 키 로테이션 모두 미지원.
5. **UI 일관성 부족**: 도구·연결·자격증명·스킬 페이지 각각 다른 카드 그리드, 상태 표시 통일 안 됨.

이 상태에서 OAuth refresh, External Secrets, 멀티키 로테이션, 동적 폼 검증 등을 추가하면 또 한 번의 M11급 마이그레이션이 필요하다.

## Decision

Credential/Tool/Skill 스택을 Python(FastAPI/SQLAlchemy)·React(Next.js/shadcn) 기반의 Moldy 고유 모델로 그린필드 리라이트한다. 인증 해석 경로를 단일화하고, OAuth refresh, External Secrets, 멀티키 로테이션, 동적 폼 검증을 같은 도메인 모델 안에 통합한다.

### 핵심 결정

| # | 결정 | 근거 |
|---|---|---|
| 1 | **이원화 폐기** | Credential 단일화. Connection 모델·라우터·서비스 모두 삭제. Tool은 `definition_key + parameters + credential_id FK`로 단일 경로. |
| 2 | **Cipher V2** | HKDF-SHA256, AES-256-GCM, 단일 블롭 Base64 `[0x01][salt 32B][authTag 16B][ciphertext]`. HKDF info는 `b'moldy-encryption-v1'`. 멀티키 식별은 `credentials.key_id` 별도 컬럼. |
| 3 | **LLM 모델 통합** | `models` 테이블 유지하되 `api_key_encrypted` 컬럼 제거. `agents.llm_credential_id` FK 추가. `llm_providers` 테이블 폐기. LLM API 키도 신규 Credential로. |
| 4 | **OAuth2 자동 refresh** | `expirable` typeOptions 토큰 만료 검사 → refresh → 재암호화 → audit log. 동시성: `SELECT ... FOR UPDATE`로 직렬화. |
| 5 | **External Secrets (Vault)** | HVAC SDK 실구현. feature flag(`settings.external_secrets_enabled`)로 기본 off. `__external__: { provider, ref }` 마커 런타임 해석. |
| 6 | **자동 키 로테이션** | APScheduler 잡 `rotate_credentials_to_active_key` 주1회. `key_id != active_key_id`인 row 배치 재암호화. audit log `rotate`. |
| 7 | **마이그레이션** | `m13_greenfield_credentials` 단일 마이그레이션. 모든 관련 테이블 DROP + CREATE + `agents.llm_credential_id` ADD. PoC라 dev DB 폐기 OK. downgrade는 `NotImplementedError`. |
| 8 | **단일 PR** | 신규 파일 위주 ~80파일. dual 시스템 공존 회피. 마일스톤별 커밋으로 리뷰 가독성 확보. |
| 9 | **브랜딩 검증** | `scripts/check_branding.py`가 CI 게이트. 설정된 금지 식별자, 패키지 prefix, 자산 SHA-256 블랙리스트를 검사한다. |

### 범위 밖

- 범용 노드 시스템 전체 — 도구는 `ToolDefinition` 단일 타입으로 단순화
- 임의 코드 실행 표현식 엔진 — `={{ $credentials.<field> }}`만 평가하는 한정 인터폴레이터
- 엔터프라이즈 전용 모듈 — 현재 제품 범위 밖
- 외부 UI 컴포넌트 포팅 — React+shadcn으로 새로 작성

## Consequences

### Positive

- 인증 해석 경로 단일화: `tool.credential_id` 직결, 분기 폐기
- OAuth/Vault/로테이션 등 운영 기능 1차 도입
- Cipher V2로 키 라이프사이클 관리 가능
- UI 일관성: 동일한 DataTable + 상태 칩 + 동적 폼 렌더러
- 신규 도구·자격증명 추가 비용 감소(정의만 등록)

### Negative

- dev DB 데이터 폐기 (PoC 단계라 수용)
- 단일 PR 리뷰 부담 (마일스톤 커밋으로 완화)
- 학습 곡선: 팀이 신규 도메인 모델 숙지 필요

### Risks & Mitigations

| 리스크 | 대응 |
|---|---|
| 브랜딩 정책 위반 | `scripts/check_branding.py` CI 게이트 강제 |
| OAuth refresh 동시성 | `oauth2_base`에서 `SELECT ... FOR UPDATE` 직렬화 |
| 채팅/트리거 회귀 | M5에서 chat_service 재작성 후 즉시 채팅+도구+트리거+MCP 시나리오 회귀 테스트 |
| Vault 의존성 | feature flag 기본 off, env_provider로 폴백 |
| 라이선스 적합성 | 의존성 라이선스 검토 및 공개 배포 전 최종 확인 |

## Implementation

마일스톤 정의는 `tasks/archive/CHECKPOINT-greenfield-credentials.md`, 상세 파일/스펙은 루트 `PLAN.md`, 작업 추적은 TaskList(`tth-greenfield-credentials` 팀).

작업 순서:
- M0 거버넌스(이 ADR 포함) → M1 브랜딩 검증 + Cipher V2 → M2 Credential + Vault → M3 Tools + MCP → M4 Skills + m13 마이그레이션 → M5 agent_runtime 재배선 + cron → M6 프론트엔드.

## References

- 이전 ADR: ADR-007(field_keys), ADR-008(Connection — 본 ADR로 폐기 승계)

## 공유 자원에서 사용할 계정

사용자별 도구와 MCP 서버는 실행 주체가 직접 연결한 계정을 사용한다. 소유자 계정을 빌려주는 공유 모드로 바꿀 때는 자원과 자격증명의 공유 권한을 다시 확인한다. 회사 자격증명의 사용자는 회사가 정하므로 자원을 공유해도 계정의 사용자가 늘어나지 않는다. 선택한 모델 자격증명이 유효하지 않으면 운영자나 다른 사용자의 기본 키로 호출하지 않고 선택을 바로잡을 수 있게 한다.

자격증명을 삭제해도 도구는 보존하고 연결만 비운다. 반대로 진행 중이던 룸 뉴스 도구를 재개할 때는 최초 호출의 연결을 그대로 확인한다. 최초 연결이 없었던 경우도 같아야 재개 도중 계정 주체가 달라지지 않는다. [계정 모드](../../backend/app/services/credential_mode_service.py) · [모델 자격증명 선택](../../backend/app/services/credential_resolver.py) · [룸 뉴스 재개](../../backend/app/services/room_run_news_selection.py) · [도구 참조](../../backend/app/models/tool.py)

## 자격증명 전송 목적지와 MCP 설정 공유

MCP 가져오기와 내보내기는 Claude Desktop의 `mcpServers` 객체 형식을 사용한다. 서버 항목에 선택적으로 자격증명 참조와 설명을 추가할 수 있어 기존 설정 파일을 그대로 가져올 수 있다. MCP 서버의 환경 변수와 헤더에는 자격증명 참조를 저장하고 연결할 때 실제 값을 구한다. 설정을 내보낼 때도 참조만 전달해야 다른 환경으로 복사한 파일에 비밀 값이 남지 않는다. 자격증명을 쓰는 서버는 등록과 가져오기에서 같은 URL 검사를 거친다. 수정 시에는 URL이나 자격증명이 바뀌면 다시 검사하고, 실행 시에는 허용된 목적지를 확인할 수 있어야 연결을 연다.

HTTP 도구도 실행기에 자격증명의 목적지 제한을 전달한다. 연결된 자격증명을 쓸 때는 사용자나 모델이 별도로 제시한 인증 헤더를 거부해 등록된 인증 정보를 덮어쓸 수 없게 한다. [MCP 모델](../../backend/app/models/mcp_server.py) · [내보내기](../../frontend/src/lib/api/mcp.ts) · [등록·수정](../../backend/app/services/mcp_service.py) · [실행 전 검사](../../backend/app/agent_runtime/mcp_destination.py) · [HTTP 도구](../../backend/app/tools/definitions/http_request.py) · [가져오기 형식](../../frontend/src/lib/types/mcp.ts)

## 연결을 복구할 사람과 시점

대화에서는 실행자가 직접 연결할 수 있는 사용자별 자원에만 연결 버튼을 표시한다. 공유 계정과 모델 키는 관리 화면으로 안내한다. 준비 상태 응답도 본인이 연결할 때만 필요한 자격증명 종류를 보여 주고, 소유자에게 알리는 데 쓰는 식별자는 서버에 둔다. 대화는 연결을 기다릴 수 있지만 트리거와 호출 API는 차단 결과를 돌려주고, 하위 에이전트는 부모 그래프를 멈추지 않고 해당 호출을 거절한다.

OAuth 창은 브라우저가 허용하는 클릭 시점에 열고, 자원 바인딩과 공급자 인증이 모두 성공했을 때 완료를 표시한다. 바인딩에 실패하면 창을 닫는다. MCP 추가 권한의 재시도 횟수는 대화에 귀속해 런타임이 다시 만들어져도 한도가 유지된다. 발견한 도구 목록은 회사·계정·바인딩 자격증명을 캐시 키에 반영해 서로 다른 계정의 결과가 섞이지 않게 한다. [연결 안내](../../frontend/src/components/chat/connection/connection-actions.tsx) · [준비 상태](../../backend/app/services/readiness_items.py) · [실행별 연결 처리](../../backend/app/agent_runtime/runtime_preparation.py) · [OAuth 완료 조건](../../frontend/tests/components/readiness/credential-binding-dialog-oauth.test.tsx) · [재시도](../../backend/tests/authz/test_f12_mcp_auth_errors.py) · [도구 캐시 격리](../../backend/tests/authz/test_f12_mcp_cache_identity.py)

## 도구 등록과 MCP 검토

가져오기 화면은 MCP 서버 목록의 형식만 확인한다. 서버별 등록 가능 여부는 API가 판정해야 UI와 서버가 서로 다른 정책으로 같은 구성을 거절하는 일을 피할 수 있다. 발견한 도구의 승인과 특정 사용자·팀의 사용 차단은 각각 관리한다. 운영자는 회사의 검토 설정과 자신의 관리 권한에 따라 정의를 검토한다.

도구를 만들 때 연결 가능한 자격증명의 종류는 카탈로그 정의에서 가져온다. 허용 목록이 비어 있으면 자격증명 없이 등록할 수 있다. 실행 중 에이전트가 제공할 입력도 있으므로 도구 등록 화면에서는 실행 인자가 비어 있다는 이유만으로 저장을 막지 않는다. [가져오기](../../frontend/src/app/mcp-servers/_components/mcp-import-dialog.tsx) · [도구 검토](../../frontend/src/app/mcp-servers/_components/mcp-server-detail-dialog.tsx) · [연결 종류](../../frontend/src/app/tools/_components/tool-create-dialog.tsx) · [입력 검증](../../frontend/src/components/shared/dynamic-fields-form.tsx)

## 키 교체와 기존 참조 복구

키를 교체할 때는 구형 암호문을 쓴 키로도 읽을 수 있어야 한다. 구형 형식의 초기화 벡터를 후보 키마다 다시 계산하고, 재암호화에 실패한 행은 기존 키 식별자를 보존한 채 이번 배치에서 제외한다. 그래야 복구가 필요한 행 때문에 다른 자격증명의 교체까지 멈추지 않는다. 외부 비밀을 조회할 수 없는 경우에는 원래 참조를 남겨 호출부가 누락 원인을 알릴 수 있게 한다. 중복 시스템 자격증명을 정리하는 이관은 남길 행으로 참조를 먼저 옮겨 기존 에이전트의 연결을 보존한다. [키 교체](../../backend/app/credentials/rotation.py) · [구형 암호문 테스트](../../backend/tests/test_cipher.py) · [외부 참조 테스트](../../backend/tests/test_external_secrets.py) · [참조 이관](../../backend/alembic/versions/m39_dedupe_system_credentials.py)

## 공급자가 결정하는 인증과 연결 검사

OAuth 콜백은 확인한 인증 코드를 자격증명 정의의 기존 인증 훅에 전달한다. 토큰 교환 형식은 공급자별 정의에서 처리한다. 연결 검사 역시 공급자 특성에 맞춘다. Anthropic 키는 모델 목록 요청으로 확인해 검사 때문에 생성 비용이 발생하거나 특정 모델에 대한 호출 권한까지 필요해지지 않게 한다. [OAuth 처리](../../backend/app/credentials/oauth_service.py) · [Anthropic 검사](../../backend/app/credentials/definitions/anthropic.py)
