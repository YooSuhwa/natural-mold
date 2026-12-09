# ADR-007: Credentials `field_keys` 비암호화 캐시 컬럼

## 상태: 승인됨

## 날짜: 2026-04-17

## 맥락

`GET /api/credentials`는 각 credential에 대해 `data_encrypted`를 Fernet으로 복호화하고 JSON 파싱하여 `field_keys` 목록(키 이름만)을 응답에 포함하는 구조였다. M7 도입 전에는 `credential_service.extract_field_keys()` → `resolve_credential_data()` → `decrypt_api_key()` 경로가 list 결과를 순회하며 호출되어 행 수만큼 복호화가 반복됐다. DB 쿼리는 한 번이었다.

- 100 credential 기준 응답 추정 지연: ~1–2초 (CPU 바운드)
- 복호화 비용이 credential 증가에 선형 비례

## 결정

`credentials` 테이블에 `field_keys` 컬럼을 추가한다:

- 타입: `sa.JSON()` (PostgreSQL JSONB 매핑, SQLite aiosqlite 호환)
- 기존 행의 필드 이름을 알 수 없으므로 NULL을 허용
- 저장 내용: **키 이름 목록만** (예: `["api_key"]`, `["client_id", "client_secret"]`) — 필드 값은 암호화한 `data_encrypted`에 저장

자격증명 데이터를 저장할 때 필드 이름도 함께 기록해 목록을 조회할 때마다 비밀 값을 열 필요가 없게 한다. [자격증명 저장](../../backend/app/credentials/tenant_encryption.py)

### M7 이관 시 기존 행 처리

M7은 NULL을 허용하는 JSON 열을 추가한다. 기존 자격증명이 있으면 건수를 확인해 경고만 남긴다. 이관에서 기존 암호문을 일괄 복호화하면 이미 폐기한 Fernet 처리 코드를 다시 유지해야 하기 때문이다. [M7 마이그레이션](../../backend/alembic/versions/m7_add_credential_field_keys.py)

현재 자격증명 목록 API는 저장된 필드 이름을 읽고, NULL이면 빈 목록을 반환한다. 필드 이름은 자격증명 데이터를 암호화해 저장할 때 갱신한다. [목록 응답](../../backend/app/routers/credentials.py) · [암호화와 필드 이름 저장](../../backend/app/credentials/tenant_encryption.py)

## 대안

- **A. Runtime lazy write-through**: 컬럼만 추가하고 read 경로에서 NULL → 복호화 → 저장. 단순하지만 read에 write 부작용 발생, 동시성 주의 필요.
- **B. Runtime lazy fallback만**: 마이그레이션에서 backfill 없이 NULL로 두고 생성/갱신 시점에만 캐시. 기존 값의 이름을 즉시 제공하려면 읽는 쪽에서 복호화해야 한다.
- **C. 별도 테이블 `credential_meta`**: 메타데이터 분리. 과도한 구조화 — 이 케이스에는 불필요.
- **D. 응답 스키마에서 `field_keys` 제거**: 클라이언트 호환성 깨짐. UI가 이 목록으로 form UI를 구성 중이므로 기각.

## 결과

### 긍정

- List API 응답 시 복호화 0회 (캐시 히트 시)
- 응답 스키마 불변 → 클라이언트 변경 불필요
- 기존 행이 있어도 이관 시 복호화 키가 필요하지 않다.

### 부정

- `credentials` 테이블에 컬럼 1개 추가 (미미)
- 필드 이름이 비어 있는 기존 행은 데이터를 다시 저장하기 전까지 목록에서 구성 항목을 확인하기 어렵다.

### 보안

- `field_keys`는 **키 이름만** 저장. 값이 아님.
- 기존에도 API 응답에 키 이름이 노출되었으므로 기밀성 악화 없음.
- 비밀 값은 별도의 암호화 열에 저장한다.

## 관련 문서

- 플랜: `~/.claude/plans/c-credentials-list-glistening-kurzweil.md`
- 완료된 실행 기록: `docs/exec-plans/completed/backlog-c-field-keys-cache.md`
- 이전 ADR: ADR-005(Builder/Assistant), ADR-003(스킬+메모리)
