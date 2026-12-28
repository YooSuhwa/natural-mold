# Operator Setup — 운영 환경 셋업 체크리스트

운영 배포 전 반드시 통과해야 하는 환경 변수 셋업입니다. `APP_ENV=production`
으로 부팅하면 서버가 직접 검증하여 문제가 하나라도 있으면 **부팅을 거부**합니다
(`app/security/production_check.py` 참조).

ADR-016 §8.4 / HANDOFF #2.

---

## 1. 필수 환경 변수

| 변수 | 운영 값 | 생성 명령 |
|------|---------|-----------|
| `APP_ENV` | `production` | — |
| `JWT_SECRET` | 32+ 자 랜덤 문자열 | `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `COOKIE_SECURE` | `true` | — (HTTPS 필수) |
| `ALLOW_FIRST_USER_AS_ADMIN` | `false` | 운영 배포에서 항상 비활성 |
| `CORS_ALLOWED_ORIGINS` | 실제 프론트 origin 콤마 구분 | 예: `https://moldy.example.com,https://staging.moldy.example.com` |
| `ENCRYPTION_KEYS` | 64자 hex 키 (콤마 구분) | `python -c "import secrets; print(secrets.token_hex(32))"` |
| `ACCOUNT_PUBLIC_ORIGIN` | 운영 `https://moldyai.com`, 스테이징은 별도 HTTPS 주소 | 재설정 링크를 만드는 기준 주소 |
| `ACCOUNT_MAIL_TEST_RECIPIENT` | 운영자가 접근할 시험 수신 주소 | 관리자 화면 시험 메일의 허용된 수신자 |

내부 구간(Postgres, OpenFGA, OpenBao) TLS 설정은 [7. 내부 구간 TLS와 인증서](#7-내부-구간-tls와-인증서)를
따릅니다. `APP_ENV=production`에서는 이 설정도 부팅 검증 대상입니다.

선택:
- `COOKIE_DOMAIN` — 서브도메인 공유 시 (`.moldy.example.com`)
- `COOKIE_SAMESITE` — cross-site fetch 필요 시 `none` (단 `COOKIE_SECURE=true` 강제)

---

## 2. 운영 검증

배포 직전에 동일 검증을 수동 실행하려면:

```bash
APP_ENV=production python -c "
from app.config import settings
from app.security.production_check import enforce_production_safety
enforce_production_safety(settings)
print('OK — production settings clean')
"
```

문제가 있으면 어떤 변수가 왜 잘못됐는지 액션 가능한 메시지로 출력합니다.

---

## 3. 부팅 거부 예시

`APP_ENV=production` 인데 `COOKIE_SECURE=false`로 부팅 시도:

```
RuntimeError: Refusing to start with insecure production settings:
  - COOKIE_SECURE=false. Set true so browsers refuse to send auth
    cookies over plain HTTP.
Fix the above and restart, or set APP_ENV=dev to bypass
(local development only).
```

---

## 4. 첫 운영자 계정 부트스트랩

운영 DB에 마이그레이션을 적용한 뒤, 배포 관리자만 접근하는 셸에서 실행합니다.
서버와 같은 DB 설정을 사용하세요.

```bash
cd backend
uv run python -m app.seed.first_operator --email operator@example.com --name "첫 운영자"
```

명령은 비밀번호를 터미널에서 숨겨 입력받고, 운영자 계정과 기본 회사·조직
멤버십을 한 트랜잭션에서 생성합니다. 이미 플랫폼 운영자가 있거나 이메일이
등록돼 있으면 종료합니다. 운영 배포에서 `ALLOW_FIRST_USER_AS_ADMIN=false`를 유지합니다.

운영자로 로그인한 뒤 **설정 → 시스템 자격증명 → 계정 메일**에서 발송 키와 발신 주소를
후보로 저장합니다. 시험 메일의 확인값을 입력해 활성화하고, 실제 로그인 도메인에서 생성된
재설정 링크가 같은 HTTPS 사이트로 돌아가는지 확인합니다. `ACCOUNT_MAIL_ISSUANCE_PAUSED=true`는
새 메일 발급을 멈춥니다. 이미 받은 유효 코드와 링크는 계속 확인할 수 있습니다.

운영에서는 가입 시 이메일 인증을 항상 거칩니다. 개발 환경에서만 `ACCOUNT_MAIL_SIGNUP_ENABLED=false`로
기존 가입 절차를 사용할 수 있습니다. 개발 환경에서 `ACCOUNT_MAIL_BOOTSTRAP=true`를 켜면
`RESEND_API_KEY`와 `RESEND_FROM`으로 발송 설정 후보를 만들 수 있습니다. 이 경우에도 관리자 화면에서
테스트 메일의 확인값을 입력해야 발송이 활성화됩니다.

기존 인스턴스를 전환할 때는 새 인증 API와 프런트가 모두 배포될 때까지 가입을 닫습니다.
모든 서버가 토큰의 세션 버전을 검증한 뒤 재설정을 엽니다. 이전 버전 서버로 복귀하면
폐기한 접근 토큰을 다시 받아들일 수 있으므로 발급 중단으로 대응합니다.

### 이메일을 아직 확인하지 않은 계정의 복구

`support@moldyai.com`으로 접수된 요청은 별도로 확인한 기존 연락 수단을
통해 계정 소유를 확인합니다. 문의 주소나 조직 소속만으로는 승인할 수
없습니다. 독립적으로 확인하지 못한 요청은 보류합니다.

확인이 끝나면 배포 셸의 비공개 터미널에서 아래 명령을 실행합니다.

```bash
cd backend
uv run python -m app.seed.support_recovery \
  --operator operator@example.com --account member@example.com \
  --ticket MOLDY-123 --ownership-verified
```

링크는 30분 동안 한 번만 유효합니다. 확인된 별도 연락 수단으로 전달하고
문의 티켓에는 링크 원문이나 비밀번호를 남기지 않습니다. 사용자에게는 새
비밀번호로 로그인한 뒤 계정 설정에서 기존 이메일을 확인하도록 안내합니다.

---

### 스테이징 계정 메일 검수

릴리스 작업이 검수할 커밋으로 HTTPS 스테이징을 띄운다. 이 실행에만 쓰는 DB와 테스트 계정을 사용하고, 계정 메일 설정을 관리자 화면에서 활성화한다. 복구 링크의 `ACCOUNT_PUBLIC_ORIGIN`은 이 스테이징의 프런트 origin으로 설정한다. 릴리스 작업은 테스트 성공·실패·미실행 모두에서 자신이 띄운 인스턴스와 DB를 정리하고 그 결과를 남긴다. Resend 수신함은 서비스의 보관 기간을 따른다.

스테이징 앞단에서 `/.well-known/moldy-account-e2e.json`을 인증 없이 제공한다. 배포 시 생성한 JSON에 체크아웃한 `commit`, 이 검수 인스턴스의 `deploymentId`, HTTPS `apiOrigin`을 넣는다. 이 파일은 검수 인스턴스에만 제공한다. 러너는 체크아웃 및 배포 기록이 일치할 때만 브라우저를 연다.

| 실행 환경 변수 | 값 |
|---|---|
| `ACCOUNT_E2E_STAGING_ORIGIN` | 스테이징 프런트의 HTTPS origin |
| `ACCOUNT_E2E_STAGING_API_ORIGIN` | 별도 HTTPS API origin. 프런트와 같으면 생략 |
| `ACCOUNT_E2E_COMMIT`, `ACCOUNT_E2E_DEPLOYMENT_ID` | 배포 기록과 같은 40자리 Git SHA, 검수 배포 식별자 |
| `ACCOUNT_E2E_STAGING_FROM` | 몰디에 등록한 발신 이메일 주소 |
| `RESEND_E2E_INBOX_DOMAIN` | Resend에서 제공한 기본 테스트 수신 도메인 |
| `RESEND_E2E_API_KEY` | 신뢰하는 릴리스 러너에 주입하는 수신·사용량 조회 키 |
| `ACCOUNT_E2E_EMAIL_RESERVE` | 테스트 메일 4건을 제외하고 고객용으로 남겨둘 일·월 최소 건수 |
| `ACCOUNT_E2E_STATE_DIR` | 같은 Resend 계정의 검수가 꾸준히 공유하는 전용 상태 디렉터리의 절대 경로 |

검수할 커밋에서 의존성과 Playwright Chromium을 설치한 뒤 릴리스 작업에서 한 번 실행한다.

```bash
cd frontend
bun --no-env-file e2e/staging/account-mail.mts
```

러너는 UTC 날짜별로 한 번만 실행한다. 동일 커밋의 성공 기록이 있거나 잔여 한도가 부족하면 `not_run`과 종료 코드 75를 반환한다. 메일 수신 실패, 확인 화면 실패, 세션 폐기 실패는 종료 코드 1로 구분한다. 성공 결과에는 실행 ID·커밋·경과 시간만 포함한다. 출시 판단에는 해당 커밋의 성공 기록과 릴리스 작업의 정리 기록을 함께 사용한다. [메일 검수 기획](exec-plans/active/2026-12-10-account-security-resend-login.md#32-사람이-개입하지-않는-가입복구-e2e)

## 5. 마이그레이션

```bash
cd backend
uv run alembic upgrade head
```

(스키마 변경이 있는 PR을 머지한 직후 항상 실행)

---

## 6. 관련 문서

- [모델 사용량 정산 복구](spend-recovery.md) — 미정산 기록 보관, 장애 확인, 키 교체와 롤백 순서
- [조직·권한 운영 가이드](org-authz-operations.md) — legacy → shadow → 유형별 enforce → RLS 전환,
  새 설정, 마이그레이션 되돌리기, OpenFGA·회사 데이터 운영, 모니터링
- `docs/exec-plans/active/org-authz-plan.html` 15.1·15.2.1 — Compose 구성과 전송 구간 보호 기준
- `docs/design-docs/adr-016-multiuser-auth.md` — 인증/세션 전체 설계
- `backend/.env.example` — 전체 변수 목록 + 인라인 주석
- `backend/app/security/production_check.py` — 검증 로직 (단일 소스)
- `backend/app/security/internal_tls_check.py` — 내부 구간 TLS 검증 (7절)
- `docker-compose.tls.yml` — 내부 구간 TLS Compose 오버레이 (7절)
- `backend/app/services/steer_inputs.py` — 실행 중 지시의 첨부·참조 처리 (10절)

---

## 7. 내부 구간 TLS와 인증서

`APP_ENV=production`으로 부팅하면 내부 연결도 검증합니다. 아래 중 하나라도 걸리면
부팅을 거부합니다.

| 설정 | 요구 사항 |
|------|-----------|
| `DATABASE_URL`, `MIGRATION_DATABASE_URL` (asyncpg) | `?ssl=verify-full` |
| `DATABASE_URL_SYNC` (psycopg, 체크포인터·스케줄러) | `?sslmode=verify-full&sslrootcert=<CA 경로>` |
| `OPENFGA_API_URL` | `https://...` |
| `VAULT_URL` (설정한 경우) | `https://...` |
| `OPENFGA_CA_CERT`, `VAULT_CA_CERT` (설정한 경우) | 파일이 실제로 있어야 함 |

`require`, `verify-ca`, `prefer`, `disable`처럼 서버 인증서와 호스트 이름을 함께 확인하지
않는 모드도 거부합니다. 오류 메시지에는 설정 이름과 `호스트:포트`만 나오고 계정·비밀번호는
나오지 않습니다.

예외는 `INTERNAL_PLAINTEXT_HOSTS`(콤마 구분, 기본값 빈 값)에 적은 호스트뿐입니다. 한 대의
호스트에서 기본 `docker-compose.yml`만으로 돌리는 설치는 다음처럼 서비스 이름을 적고,
쿠버네티스처럼 노드 사이를 오가는 배포는 비워 둡니다.

```bash
INTERNAL_PLAINTEXT_HOSTS=openfga,postgres,openfga-postgres
```

### 7.1 인증서 준비

회사 CA에서 서버 인증서를 발급받는 것이 원칙입니다. 준비할 파일은 세 개입니다.

| 파일 | 내용 |
|------|------|
| `ca.crt` | 서버 인증서를 발급한 CA 인증서 (PEM). Moldy와 OpenFGA가 신뢰 저장소로 사용 |
| `server.crt` | 서버 인증서 (PEM). SAN에 `postgres`, `openfga-postgres`, `openfga` 포함. 외부 DB를 쓰면 그 호스트 이름도 포함 |
| `server.key` | 서버 개인 키 (PEM, 암호 없음). 권한 `0640`, 그룹은 `MOLDY_TLS_KEY_GID`로 지정 |

평가 환경이나 회사 CA가 없을 때는 스크립트로 사설 CA와 인증서를 만듭니다.

```bash
bash scripts/internal-tls-certs.sh                 # certs/internal 에 생성
MOLDY_TLS_EXTRA_SANS=DNS:db.corp.example bash scripts/internal-tls-certs.sh   # SAN 추가
```

스크립트는 컨테이너에 마운트되는 `certs/internal`(인증서·서버 키, 디렉터리 `0750`)과
마운트되지 않는 `certs/internal-ca`(CA 개인 키 `ca.key`, `0600`)를 나눠 만듭니다. 두 번째
인자로 CA 키 위치를 바꿀 수 있습니다. `ca.key`는 인증서를 다시 발급할 때만 필요하므로
설치 호스트 밖으로 옮겨 보관하고, 인증서 디렉터리에는 절대 넣지 않습니다. `certs/`는 git과
Docker 빌드 컨텍스트에서 제외되어 있습니다.

### 7.2 Compose 오버레이로 기동

```bash
docker compose -f docker-compose.yml -f docker-compose.tls.yml up -d
```

`docker-compose.tls.yml`이 바꾸는 내용:

- `postgres`, `openfga-postgres`: `ssl=on`, 평문 TCP 접속은 `pg_hba`에서 거부
- `openfga`: `OPENFGA_HTTP_TLS_ENABLED=true`, 전용 Postgres 접속은 `sslmode=verify-full`
- `backend`(1회성 `migrate`, `authz-bootstrap` 포함): 위 표대로 세 DB URL과 `OPENFGA_API_URL=https://openfga:8080`,
  `OPENFGA_CA_CERT=/certs/ca.crt`, `PGSSLROOTCERT=/certs/ca.crt`, `INTERNAL_PLAINTEXT_HOSTS` 빈 값
- 기본 파일의 개발용 OpenFGA 기본값을 쓰지 않습니다. 루트 `.env`에 `OPENFGA_API_TOKEN`과
  `OPENFGA_DB_PASSWORD`가 없으면 Compose가 기동을 거부합니다.

인증서 디렉터리는 `MOLDY_TLS_CERT_DIR`(기본 `./certs/internal`)이며 모든 서비스에
`/certs`로 읽기 전용 마운트됩니다. OpenFGA 이미지는 root가 아닌 사용자로 돌기 때문에
`server.key`(`0640`)를 파일 그룹으로 읽습니다. 루트 `.env`에 `server.key`의 그룹 ID를
`MOLDY_TLS_KEY_GID`로 적으면 오버레이가 OpenFGA 컨테이너에 그 그룹을 추가합니다(값이 없으면
Compose가 기동을 거부합니다). 스크립트는 마지막 줄에 넣을 값을 출력합니다. 회사 인증서도
같은 권한(`server.key` `0640`, 디렉터리 `0750`)으로 둡니다.

### 7.3 외부 Postgres·OpenBao를 쓸 때

- 유닉스 소켓 접속(`?host=/run/postgresql`처럼 네트워크 호스트 없이 절대 경로만 지정)은
  호스트 밖으로 나가지 않으므로 TLS 없이 허용합니다. 반대로 URL에 `host`·`hostaddr` 쿼리가
  있으면 실제 접속 대상이 바뀔 수 있어 `INTERNAL_PLAINTEXT_HOSTS` 예외를 적용하지 않습니다.
- `postgres://` 등 sqlite가 아닌 모든 DB URL이 검증 대상입니다.
- asyncpg는 SQLAlchemy URL의 `sslrootcert`를 받지 않습니다. `DATABASE_URL`에는
  `ssl=verify-full`만 넣고 CA 경로는 환경 변수 `PGSSLROOTCERT`로 지정합니다.
- `DATABASE_URL_SYNC`는 libpq 형식이라 URL에 `sslrootcert=`를 직접 넣습니다.
- OpenBao·Vault는 `VAULT_URL=https://...`, 사설 CA면 `VAULT_CA_CERT=<경로>`를 지정합니다.
- 바꾼 뒤 [2. 운영 검증](#2-운영-검증) 명령으로 부팅 전에 확인합니다.

### 7.4 TLS 통합 레인

TLS 구성이 실제로 접속되는지는 Docker가 있는 환경에서 아래 명령으로 확인합니다. 임시
Compose 프로젝트를 새 인증서로 띄워 asyncpg·psycopg·OpenFGA 접속과 평문 접속 거부를
확인하고, 끝나면 프로젝트와 볼륨을 지웁니다.

```bash
bash scripts/run-internal-tls-lane.sh
```

### 7.5 기존 운영 설치 업그레이드

이 검증이 들어간 버전으로 올리면, 내부 URL이 평문인 기존 운영 설치는 부팅이 거부됩니다.
배포 전에 7.2처럼 TLS를 켜거나, 같은 호스트 Compose 설치라면 `INTERNAL_PLAINTEXT_HOSTS`를
설정합니다.

## 8. 회사 기준 RLS와 DB 역할 분리 (I-06, m92)

`DB_RLS_ENABLED`는 기본값 `false`입니다. 켜기 전에는 m92가 비활성 정책을 만듭니다. 다중 회사 운영 환경(`APP_ENV=production`, `DEPLOYMENT_MODE=multi_tenant`)에서는 PostgreSQL과 `DB_RLS_ENABLED=true`가 필수입니다. 단일 회사 운영 환경에서도 켜면 같은 역할 검사를 거칩니다.

### 8.1 역할

| 역할 | 접속 설정 | 권한 |
|------|-----------|------|
| 마이그레이션 역할 | `MIGRATION_DATABASE_URL` | 모든 테이블 소유자, `BYPASSRLS`(또는 superuser). 이관과 초기 설정에서만 사용 |
| 앱 역할 | `DATABASE_URL`, `DATABASE_URL_SYNC` | 소유자가 아님, `NOBYPASSRLS`, superuser/우회 역할의 구성원도 아님. 테이블별 DML과 감사 정리 함수 실행 권한 |

`au01`부터 앱은 `audit_events`에 기록을 추가하고 조회할 수 있습니다. 보관 기간이 지난 기록은
`purge_audit_events`로, 폐기일이 지난 회사의 기록은 `purge_deleted_tenant_audit`로만 지웁니다.
역할을 분리하지 않은 로컬 개발 DB에서도 같은 함수를 쓰지만 테이블 소유자의 권한은 유지합니다.

매일 전날까지의 감사 기록을 UTC 날짜와 회사별로 나눠 `AUDIT_ARCHIVE_DIR`에 JSONL로 백업합니다.
기본 경로는 `DATA_ROOT` 아래 `audit-archive`입니다. 배포할 때는 별도 저장장치를 연결하세요.
회사별 `audit_retention_days`는 기본 365일이며 90~3650일 사이로 설정할 수 있습니다.
회사를 폐기할 때는 당일 기록도 백업하고 회사 폴더의 `retention.json`과 폐기 내역에 보관 기간을 남깁니다.
해당 기간이 지난 회사 파일은 정리하고, 회사에 속하지 않는 `platform` 폴더의 파일은 보존합니다.

`RETENTION_SWEEP_ENABLED=false`여도 백업과 백업 파일 정리는 계속하고 매일 하는 DB 정리는 생략합니다.
백업에 실패하면 DB 정리나 회사 폐기를 멈춥니다. 저장 공간과 쓰기 권한을 확인하고 손상된 파일이 있다면
정상 백업으로 복원하세요. 다음 작업에서 빠진 기록을 다시 복사합니다.

체크포인터(`DATABASE_URL_SYNC`)와 APScheduler 작업 저장소는 시작할 때 테이블을 만들려고 합니다. 역할을 분리하면 m92가 마이그레이션 역할로 `checkpoint*`·`apscheduler_jobs` 테이블을 미리 만들고, 앱은 LangGraph 마이그레이션이 모두 기록되어 있으면 `setup()`을 건너뜁니다. 그래서 앱 역할에는 스키마 `CREATE` 권한이 필요 없습니다. LangGraph를 올려 새 체크포인트 마이그레이션이 생기면 앱이 `setup()`을 다시 시도하므로, 업그레이드 전에 마이그레이션 역할로 `alembic upgrade head`를 먼저 실행하거나 그 한 번만 `CREATE` 권한이 있는 역할로 기동합니다.

### 8.2 기존 설치 전환 순서

1. 백업을 복원한 격리 DB에서 먼저 진행합니다. 체크포인트 검사(8.3절)의 불일치는 해결하고, 회사 정보가 없거나 연결된 대화가 없는 건은 별도 분류합니다. 소속을 확인할 수 없는 작업은 재개하지 않습니다.
2. 트래픽과 예약 실행을 중지하고 API와 워커의 쓰기가 끝나면 진행 중인 작업과 마지막 체크포인트를 기록합니다. 이관 자체가 강제 정책을 설정할 수 있습니다.
3. 기존 소유자를 이관 역할로 유지하고 `CREATE ROLE moldy_app LOGIN NOBYPASSRLS`로 별도 앱 역할을 준비합니다. 비밀번호는 비밀 저장소로 주입합니다. 소유권을 옮겨야 하면 대상과 영향 범위를 확인하고 이관 역할에만 넘깁니다. 개발 Compose의 기본 역할을 운영에 쓰지 않습니다.
4. 이관 작업에만 `MIGRATION_DATABASE_URL`을 주고 앱 역할의 두 URL과 `DB_RLS_ENABLED=true`를 설정합니다. backend에서 `alembic upgrade head`를 실행합니다. 이후 이관에도 플래그를 유지합니다. 이미 m92를 지났다면 권한 부여가 자동으로 반복되지 않습니다.
5. 같은 헤드로 이관한 빈 DB와 실물 테이블, 정책 식, 런타임 테이블, 시퀀스 및 이관 역할의 기본 권한을 대조합니다. 누락은 `rls_policies.grant_app_role_sql`과 각 이관의 권한을 검토해 개별 보완합니다. i80·i81의 Room 테이블 7개에는 UPDATE를 부여하지 않습니다. 기존 체크포인트 테이블이 있으면 라이브러리 이관 이력도 확인합니다.
6. 이관 환경에서 `python -m app.migrations.org_authz_v1.rls_activation enable --lock-timeout 5s`로 정책을 다시 설치해 ENABLE과 FORCE를 적용합니다. 이 명령은 DML 권한을 주지 않습니다. 잠금 시간 초과나 정책 누락 시 기동을 중단합니다.
7. 이관 비밀을 제거한 환경에서 API와 두 워커를 시작합니다. 동기·비동기 연결이 같은 서버와 DB, 같은 앱 역할을 사용하고 소유권·우회 권한이 없으며 필요한 권한과 강제 정책을 갖춰야 합니다. 회사 A와 B의 읽기·쓰기 격리 및 저장된 작업 재개를 확인한 뒤 트래픽을 엽니다.

실패하면 트래픽을 닫은 채 권한과 정책을 복구합니다. 필요하면 강제 RLS를 지원하는 직전 버전과 검증한 백업으로 복원합니다. `disable`과 플래그 해제는 격리 DB에서 역방향 이관을 시험할 때만 사용합니다.

### 8.3 점검

같은 릴리스와 PostgreSQL 버전을 사용하는 빈 DB에 앱 역할을 분리하고 이관과 강제 정책 적용을 마칩니다. 아래 첫 명령은 이 격리 DB에서, 두 번째 명령은 운영 복제본에서 실행합니다. 모두 이관 작업의 두 역할 설정이 필요합니다. 각 환경에서 실제로 객체를 만드는 이관 역할을 사용합니다.

```bash
python -m app.migrations.org_authz_v1.rls_activation reference --file /tmp/moldy-rls-release.json
python -m app.migrations.org_authz_v1.rls_activation audit --file /tmp/moldy-rls-release.json
```

기준 파일은 테이블 이름과 정책 해시만 포함합니다. 신뢰할 수 있는 경로로 옮기고 릴리스마다 새 경로를 사용합니다. 명령은 읽기 전용 트랜잭션에서 테이블 목록, 정책 식, 역할 권한과 시퀀스 및 기본 권한을 대조합니다. i80의 `room_assignment_status_outbox_seq_seq`에는 USAGE만 허용합니다. 실패하면 출력된 항목을 복구하고 다시 검사합니다. API의 기동 검사는 별도로 실행합니다.


- `python -m app.tenancy.checkpoint_audit --json`: 체크포인트 메타데이터의 회사와 대화의 회사를 대조합니다. 다른 회사로 기록된 스레드가 있으면 종료 코드 1.
- m92 이후 새 테이블은 `app/migrations/org_authz_v1/rls_manifest.py`에 분류하고 정책을 넣는 마이그레이션이 필요합니다(분류가 없으면 단위 테스트와 `enable`이 실패).

---

## 9. 백그라운드 작업·작업 종료 알림·에이전트 인박스 (기본 켬)

세 스위치의 기본값은 `true`입니다. 서버는 기능을 제공하고, 누가 쓸지는 회사 설정과 조직 설정의 **기능** 화면에서 정합니다. 화면에서 바꾼 값은 다음 요청부터 적용되고 `.env` 편집이나 재시작이 필요 없습니다.

| 환경 변수 | 기본 | `false`로 두면 (설치 전체 긴급 정지) |
|---|---|---|
| `INDEPENDENT_CHAT_JOBS_ENABLED` | `true` | 새 백그라운드 작업 접수를 막습니다. 이미 접수한 작업은 끝까지 진행합니다. |
| `CHAT_WORK_NOTIFICATIONS_ENABLED` | `true` | 사용자 알림함으로 가는 새 작업 종료 알림만 막습니다. 작업 접수·실행, 부모 대화의 결과, 승인 요청은 그대로입니다. 정지 전에 쌓인 알림은 발송됩니다. |
| `INBOX_AGENT_SOURCES_ENABLED` | `true` | 에이전트가 대화에 넣는 새 입력(자식 결과, 후속 지시, 다른 대화의 요청·회신)을 막습니다. 이미 기다리던 작업 런은 계속 풀립니다. |

개인과 신규 회사는 백그라운드 하위 에이전트와 작업 종료 알림을 기본으로 씁니다. 두 기능은 따로 켜고 끕니다. 알림을 꺼도 하위 에이전트의 결과는 맡긴 대화로 돌아옵니다.

### 9.1 기존 설치 업그레이드

**p01 유료 스킬 평가**

이 버전부터 유료 스킬 평가는 LLM Gateway로만 모델을 호출합니다. 이전 버전에서 접수한 유료 평가가 끝나지 않았으면 `alembic upgrade head`가 데이터를 바꾸지 않고 멈춥니다. 다음 순서로 업그레이드하세요.

1. 새 유료 평가의 접수를 닫습니다. 기본 Compose에서는 `docker compose stop office-gateway`로 웹 화면을 내립니다. 이미 열어 둔 화면은 API 포트(기본 8001)로 바로 접수하므로 이 포트도 방화벽이나 앞단 프록시에서 막습니다. 진행 중인 평가는 API 프로세스에서 실행되므로 API와 워커는 끄지 않습니다. `SKILL_EVALUATION_ENABLED=false`나 회사 정책으로 평가를 끄면 진행 중인 평가까지 실패하므로 이 단계에서는 쓰지 않습니다.
2. 진행 중인 평가가 끝날 때까지 기다립니다. 다음 명령이 `0`을 출력하면 모두 끝난 상태입니다. 기다리기 어려운 평가는 접수를 닫기 전에 평가 화면에서 취소하세요.

   ```bash
   docker compose exec postgres psql -U moldy -d moldy -qAt \
     -c "SET app.scope = 'platform'" \
     -c "SELECT count(*) FROM skill_evaluation_runs WHERE status IN ('queued', 'running', 'grading') AND run_config->>'v' = '2'"
   ```

3. 새 버전으로 업그레이드한 뒤 웹 화면과 API 포트를 다시 엽니다. 이전 버전에서 받고 접수하지 않은 견적은 만료되므로 평가 화면에서 다시 받습니다.

마이그레이션이 멈췄다면 이전 버전을 다시 시작하고 2단계부터 진행하세요. 끝난 평가의 결과와 비용 기록은 업그레이드 뒤에도 그대로 볼 수 있습니다.

**i117 기능 기본값**

| 기능 | 이전 개인 | 현재 개인 | 이전 및 기존 회사 | 신규 회사 |
|---|---|---|---|---|
| 프로젝트 룸, 몰디 오피스, 실행 중 보충 지시, 작업 종료 알림, 백그라운드 하위 에이전트 | 켬 | 켬 | 끔 | 켬 |
| 목표와 완료 조건 | 끔 | 켬 | 끔 | 켬 |
| 과거 대화 참조, 다른 대화에 요청 보내기 | 켬 | 켬 | 끔 | 끔 |
| 다른 대화의 요청 받기, 조직 작업공간 재사용 | 끔 | 끔 | 끔 | 끔 |

표는 미설정 상태의 정책입니다. 모델과 에이전트별 허용 범위, 룸 열람 권한, 요청 받기 동의는 그대로 적용됩니다. 작업공간은 조직에서 선택하고 서버 준비와 패키지별 측정 승인을 마쳐야 재사용합니다. 오피스는 웹과 같은 주소에 설치되어야 링크가 보입니다. 기본 Compose에서는 게이트웨이가 웹 포트(기본 3000)를 제공합니다. 기존 프런트엔드 컨테이너가 포트를 점유하지 않도록 함께 재생성하세요.

빈 데이터베이스에서 한 번에 `alembic upgrade head`를 실행하면 m82가 만든 기본 회사도 신규 회사로 시작합니다. 이미 리비전이 기록된 설치를 업그레이드하면 가입자가 없는 기본 회사도 기존 회사로 취급합니다.

1. 신규 회사 생성을 잠시 중지하고 새 API와 워커가 요청을 받기 전에 `alembic upgrade head`를 실행합니다. i117은 기존 회사의 `tenants.settings.feature_defaults`에 `legacy`를 기록합니다. 명시한 값은 유지하고 미설정 항목은 이전 기본값을 따릅니다. 예전 목표 허용 목록은 회사와 조직이 모두 미설정인 경우에만 적용됩니다.
2. 기존 회사에 적용하려면 회사 정책 → 기능에서 필요한 항목을 켜세요. 조직에서 끈 항목은 그대로 유지됩니다. 원복하려면 변경 이력에서 이전 값을 확인한 뒤 미설정 항목은 ‘기본값으로 되돌리기’, 직접 설정한 항목은 이전 값을 선택하세요. 조직에서는 ‘회사 설정 따르기’로 상속을 복원합니다. 새 요청부터 적용되며 진행 중인 실행에 새 기능을 주입하지 않습니다. 비상 정지와 새 요청의 접근 검사는 계속 적용됩니다.
3. 전체 버전을 되돌릴 때는 API와 워커를 중지하고 i117이 단독 최신 리비전인지 확인한 다음 `alembic downgrade i116_merge_docs_wait_indexes`를 실행하고 이전 버전을 시작하세요. 회사의 표지만 제거하고 저장한 선택은 보존합니다. 재적용 시 그 사이 만들어진 회사도 기존 회사로 분류됩니다. 새 코드가 표지 없는 이전 DB를 읽으면 기존 회사에 신규 기본값이 적용됩니다.

**i59 이전 설치**

- **기존 `.env`에 `…_ENABLED=false` 줄이 있으면 긴급 정지로 유지됩니다.** 예전 `.env.example`을 복사한 설치가 여기에 해당합니다. 화면에서 운영하려면 그 줄을 지우거나 `true`로 바꾸고 재시작하세요.
- **i59를 아직 적용하지 않은 설치**(`alembic current`가 `i58` 이하): i59는 업그레이드 전에 독립 작업을 쓰던 회사가 계속 쓰도록 회사 설정에 두 기능을 `true`로 기록합니다. 기록 대상은 마이그레이션을 실행하는 프로세스의 환경으로 정합니다.
  - 두 변수(`INDEPENDENT_CHAT_JOBS_ENABLED`, `CHAT_WORK_NOTIFICATIONS_ENABLED`)를 모두 `true`로 **적어 둔** 설치: 기존 회사 전부.
  - 하나라도 `false`로 적어 둔 설치: 기록하지 않음.
  - 적지 않은 설치(새 기본값에 맡김): 독립 작업 기록이 이미 있는 회사만. 새 기본값이 켜짐이라는 이유로 다른 회사에 기능이 생기지 않습니다.
  - 어느 경우에도 회사가 이미 저장한 값(켬·끔)은 바꾸지 않고, 개인 테넌트는 건드리지 않습니다.
  - 따라서 예전에 두 변수를 `true`로 두고 쓰던 설치는 **i59를 적용할 때까지 그 줄을 유지**하세요. 적용 뒤에는 지워도 됩니다.
- **i59를 이미 적용한 설치**: 마이그레이션은 다시 돌지 않습니다. 회사·조직에 저장된 선택과 ‘회사 설정 따르기’는 그대로입니다. 값을 저장한 적 없는 회사는 계속 꺼짐입니다.
- 예전에는 ‘백그라운드 서브에이전트’가 ‘작업 종료 알림’을 필요로 했습니다. 서브에이전트를 켜 둔 채 알림만 끈 회사·조직은 이번 버전부터 서브에이전트가 다시 동작합니다. 원하지 않으면 기능 화면에서 서브에이전트를 끄세요.

### 9.2 혼합 버전 배포 순서

에이전트 인박스 행(`conversation_run_inputs`·`conversation_run_steers`의 에이전트 출처)은 i58 이전 코드가 읽지 못합니다. 그 버전은 백그라운드 서브에이전트나 대화 간 요청 정책을 저장한 에이전트의 일반 대화도 `RUNTIME_POLICY_SNAPSHOT_INVALID`로 거절합니다. 혼합 운영 중에는 인박스 쓰기를 멈추고, 새 웹 클라이언트 배포와 신규 에이전트 정책 저장을 모든 백엔드 프로세스 교체 이후로 미룹니다.

1. 새 버전 프로세스를 올리기 전에 배포 환경에 `INBOX_AGENT_SOURCES_ENABLED=false`를 명시합니다.
2. `alembic upgrade head`로 i58~i60을 적용합니다.
3. API, 런 워커, 일반 워커를 모두 새 버전으로 교체합니다. 구버전 프로세스가 0개인지 확인합니다.
4. `INBOX_AGENT_SOURCES_ENABLED=false` 줄을 지우고(또는 `true`) 새 버전 프로세스를 다시 시작합니다. 그 뒤 새 웹 클라이언트를 배포합니다.
5. 회사 관리자가 기능 화면에서 필요한 기능을 켜고, 에이전트 편집자나 API 연동이 백그라운드 서브에이전트와 대화 간 요청 정책을 저장합니다.

되돌릴 때는 먼저 `INBOX_AGENT_SOURCES_ENABLED=false`로 새 쓰기를 멈춥니다. 에이전트 출처 행이나 회신 대기 상태가 남아 있으면 i58~i60의 downgrade는 거부합니다. 데이터는 지우지 말고 새 버전으로 다시 올린 뒤 정리하세요.

### 9.3 `CHAT_STEER_ENABLED`(진행 중인 작업에 지시 추가) 업그레이드

`CHAT_STEER_ENABLED`의 기본값은 `true`이고, 이제 설치 전체 긴급 정지 스위치입니다. 누가 쓸지는 회사 정책 → 기능과 조직 설정 → 기능의 ‘진행 중인 작업에 지시 추가’(`chat.steer`)가 정합니다. 기존 회사는 이전 기본값을 유지하고 개인과 신규 회사는 기본 켬입니다.

- **기존 `.env`에 `CHAT_STEER_ENABLED=false` 줄이 있으면 긴급 정지로 남습니다.** 예전 `.env.example`은 이 값을 `false`로 적어 두었으므로, 그 파일을 복사한 설치는 업그레이드 뒤에도 기능이 꺼진 채입니다. 화면으로 운영하려면 줄을 지우거나 `true`로 바꾸고 모든 프로세스를 다시 시작하세요.
- **환경 변수로 켜서 쓰던 회사 테넌트는 업그레이드 뒤 꺼집니다.** 예전 값을 회사 설정으로 옮기는 마이그레이션(백필)은 없습니다. 계속 쓰려면 회사 관리자가 기능 화면에서 켜야 합니다. 업그레이드 공지에 이 단계를 넣으세요.
- 조직 설정은 회사가 켠 범위 안에서만 켤 수 있습니다. 사용자는 실행 중 Enter 동작(대기열 또는 지금 반영)만 고릅니다.

### 9.4 실행 중인 하위 에이전트에 지시 (`CHILD_TASKS_ENABLED`)

하위 에이전트 하나에 지시를 보내는 기능(F04)은 ‘백그라운드 서브에이전트’(`agents.async_subagents`) 아래 하위 스위치 `agents.async_subagents.child_instructions`로 정합니다. `CHILD_TASKS_ENABLED`는 그 긴급 정지이고 **기본값은 `true`**입니다. 기존 설치에서 명시한 `false`는 유지됩니다.

1. 새 설치는 별도 설정이 필요 없습니다. 혼합 배포 중에는 모든 API·런 워커·일반 워커에 `CHILD_TASKS_ENABLED=false`를 적용합니다. 교체를 마치면 이 줄을 지우거나 `true`로 바꾸고 세 서비스를 모두 다시 시작합니다. 실행 수락, 사전 준비, 런 실행이 각각 이 값을 읽습니다.
2. 회사 관리자가 ‘백그라운드 서브에이전트’를 켜면 하위 스위치도 기본 켬으로 따라옵니다. 끄고 싶으면 회사·조직 기능 화면에서 하위 스위치만 끕니다.
3. 정지할 때는 값을 `false`로 바꾸고 다시 시작합니다. 새 지시와 새 하위 작업 기록만 막히고, 이미 실행에 묶인 하위 작업은 끝까지 진행합니다.

### 9.5 대화 목표와 후속 실행 확인

설치의 `CONVERSATION_GOALS_ENABLED`가 켜져 있어도 회사·조직의 `chat.goals`와 에이전트의 목표 사용 설정을 확인합니다. 별도 목표 워커를 띄울 필요는 없습니다. 대화 실행이 끝나면 완료 조건을 검사하고, 중간에 워커가 종료되면 대화 대기열 복구 과정에서 미처리 실행을 다시 찾습니다.

- 파일 조건을 충족하면 해당 버전으로 목표를 완료합니다. 비용·무진전·후속 횟수 한도에 도달하면 목표에 각각 `cost_limit`, `no_progress`, `followup_limit`이 표시되는지 API의 `blocked_reason`으로 확인합니다.
- 사용자 입력이 대기 중이면 그 입력을 먼저 처리합니다. 진행 중인 지시가 반영됐는지 불분명하면 목표를 자동으로 이어가지 않습니다.
- 작업 종료 알림은 `chat.work_notifications`와 사용자의 알림 설정을 따릅니다. 알림을 끈 경우 맡긴 대화에서 결과를 확인합니다.

## 10. 실행 중 지시의 첨부·자료 참조 (`CHAT_STEER_ATTACHMENTS_ENABLED`)

실행 중인 런에 「지금 반영」으로 보내는 지시에 첨부와 자료 참조를 함께 싣는 스위치입니다. 기본값은 `true`입니다. 예전 `backend/.env.example`에서 복사한 `false`는 계속 적용됩니다. 지시 자체(`chat.steer` 기능)는 이 스위치와 별개로 회사·조직 기능 화면에서 켭니다. 이 스위치는 화면이 아니라 프로세스 환경으로 정하며, 값을 바꾸면 프로세스를 다시 시작해야 적용됩니다(설정은 시작할 때 한 번 읽습니다).

### 10.1 값이 정해지는 곳

| 순서 | 출처 | 비고 |
|---|---|---|
| 1 | 프로세스 환경 변수 | Compose의 `environment:` 블록은 이 변수를 넘기지 않습니다. 루트 `.env`나 셸에 적어도 컨테이너에 닿지 않습니다. |
| 2 | `backend/.env` | Compose의 `backend`, `run-worker`, `worker`가 같은 `env_file`을 읽으므로 세 프로세스가 같은 값을 받습니다. 이미지에는 `.env`가 들어가지 않습니다(`backend/.dockerignore`). |
| 3 | 코드 기본값 | `app/config.py`의 `chat_steer_attachments_enabled`. |

값을 읽는 프로세스는 두 종류입니다. API는 새 지시의 첨부·참조를 받을지(꺼지면 HTTP 409 `STEER_ATTACHMENTS_DISABLED`)와 화면에 첨부 버튼을 보일지(`steer_attachments_enabled`)를 정합니다. 런 워커(`run-worker`, `CHAT_RUN_EXECUTION=api`인 설치는 API 프로세스)는 이미 받은 지시를 지금 런에 넣을지를 정합니다. 일반 `worker`는 대화 런을 맡지 않습니다. Compose 밖에서 배포할 때는 API·런 워커·일반 워커 모두 같은 값을 사용하세요. Compose에서 환경 파일을 바꿨다면 `docker compose up -d --force-recreate run-worker worker backend`로 컨테이너를 다시 만드세요. 단순 restart로는 새 환경을 읽지 않습니다. `docker compose config`의 `services.<이름>.environment`에서 실제로 받은 값을 확인할 수 있습니다.

### 10.2 켜기 (혼합 버전 배포 순서)

i61 이전 코드의 런 워커는 지시 행의 첨부·참조 열을 읽지 않습니다. 그런 워커가 첨부가 실린 지시를 가져가면 본문만 모델에 넣고 반영 완료로 기록하므로 파일이 조용히 빠집니다. 그래서 구버전 프로세스가 하나라도 남아 있는 동안에는 켜지 않습니다.

1. 새 버전을 올리기 전에 `backend/.env`(또는 배포 환경)에 `CHAT_STEER_ATTACHMENTS_ENABLED=false`를 명시합니다.
2. `alembic upgrade head`로 i61·i62를 적용합니다.
3. API, 런 워커, 일반 워커를 모두 새 버전으로 교체하고 구버전 프로세스가 0개인지 확인합니다.
4. 비전 미지원 모델을 쓰는 조직이 있으면, 그 조직의 이미지 설명 목적지(조직 설정의 이미지 설명 정책과 외부 접속 허용 호스트)로 런 시작 첨부 이미지가 설명되는지 먼저 확인합니다. 지시의 이미지도 같은 목적지를 씁니다.
5. `false` 줄을 지우거나 `true`로 바꾸고 런 워커와 일반 워커를 먼저, API를 다음에 다시 시작합니다. 런 워커가 아직 첨부를 받지 않는 동안 접수한 첨부 지시는 다음 런으로 넘어갑니다(10.3).

### 10.3 비상 정지 (`false`로 되돌림)

`false`로 바꾸고 API와 두 워커를 다시 시작하면 다음과 같이 동작합니다.

- 새 지시: 첨부나 참조가 있으면 API가 409로 거절하고, 화면은 텍스트만 보내거나 다음 요청으로 보내라고 안내합니다. 본문만 있는 지시는 앞에 기다리는 첨부 지시가 없으면 지금 런에 들어갑니다.
- 이미 받았지만 런이 아직 가져가지 않은 지시: 런 워커가 가져가지 않습니다. 순서를 지키려고 그 뒤에 온 지시도 함께 기다립니다. 런이 끝나면 같은 첨부·참조·이미지 설명 허용을 실은 다음 런 입력이 됩니다. 장애 처리로 대기열이 멈춘 대화는 사용자가 대기열을 재개해야 다음 런이 시작됩니다. 시작한 런은 이를 일반 첨부처럼 읽습니다.
- 런이 이미 가져간 지시: 자동 복구 대상 런에서 체크포인트의 지시와 첨부가 일치하고 모델 호출이 시작되지 않았음을 확인하면, 인계한 워커가 같은 런에서 파일을 전달합니다. 모델 호출이 시작됐지만 완료 증거가 없거나 첨부 확인에 실패하면 지시는 `needs_review`로 남습니다. 운영자는 중단한 런과 지시의 반영 여부를 확인한 뒤 사용자에게 재전송 여부를 안내하세요.
- 대기열의 입력을 지금 런으로 앞당길 때 첨부·참조가 있으면 409로 거절합니다.

아직 대기 중이거나 승인을 기다리는 첨부, 반영 확인이 필요한 첨부, 다음 실행을 기다리는 첨부는 미전송 파일 정리 대상에서 제외합니다.

런 워커가 켜져 있어도 첨부를 펼치는 미들웨어가 없는 런은 같은 규칙으로 첨부가 실린 지시를 다음 런으로 넘깁니다(`claim_steers_for_model`의 `attachments_ready`).

첨부 스위치를 켠 뒤에도 기존 복구 조건을 충족하는 텍스트 채팅은 자동 복구 대상에 들어갑니다. 런을 시작할 때 첨부가 있거나 체크포인트에 별도 자료 참조 메시지가 있으면 기존 복구 범위가 적용됩니다.

### 10.4 구버전으로 되돌리기

1. 10.3처럼 `false`로 바꾸고 새 버전의 API와 두 워커를 다시 시작합니다.
2. 아직 런에 들어가지 않은 첨부·참조 지시가 0건이 될 때까지 기다립니다. 실행 중인 런이 끝나면 다음 런 입력으로 넘어가며 줄어듭니다. `needs_review` 행은 사용자가 처리해야 줄어듭니다.

   ```sql
   BEGIN;
   SET LOCAL app.scope = 'platform';
   SELECT status, count(*) FROM conversation_run_steers
   WHERE status IN ('pending', 'held', 'needs_review')
     AND (resource_context IS NOT NULL OR image_description_admission IS NOT NULL
          OR CAST(attachment_ids AS TEXT) NOT IN ('[]', '[ ]'))
   GROUP BY status;
   COMMIT;
   ```

3. 코드만 되돌리고 스키마는 i62에 둡니다. 새 열은 기본값이 있어 구버전 코드의 쓰기를 막지 않습니다. i61의 downgrade는 첨부·참조가 실린 지시가 한 건이라도 남아 있으면(이미 반영된 기록 포함) 거부합니다. i62의 downgrade는 목표 없는 대화 작업공간이 있으면 거부합니다. 기록을 지우지 말고, 필요하면 새 버전으로 다시 올린 뒤 정리하세요.

## 11. 런 워커로 실행하기와 되돌리기 (`CHAT_RUN_EXECUTION`)

기본값 `worker`에서는 채팅·예약·Agent API 런이 그 작업 유형(`conversation.run`, `trigger.run`, `agent_api.run`)을 맡는 런 워커로 갑니다. 그 유형을 맡는 런 워커가 최근 30초 안에 하트비트를 보내지 않았으면 런을 받은 프로세스가 직접 실행합니다. 이미 작업 행이 생긴 런은 그 유형을 맡는 워커가 있는 동안 워커에 남습니다.

**부모 에이전트가 시작한 백그라운드 작업**(`start_async_task`)과 그 재개는 설정과 관계없이 런 워커만 실행합니다. `CHAT_RUN_EXECUTION=api`로 되돌린 동안에도 백그라운드 서브에이전트를 쓰는 회사가 있으면 런 워커를 최소 하나 남겨 두세요. 없으면 그 작업은 워커가 다시 뜰 때까지 기다립니다.

회사 채팅 입력·출력 보호를 켜기 전에 API 복제본과 스케줄러를 모두 새 버전으로 교체합니다. 워커 하트비트에는 API의 버전이 기록되지 않으므로 API 교체는 배포 상태에서 확인해야 합니다. 구버전 런 워커가 최근 30초 동안 하트비트를 보냈으면 보호 정책 활성화와 새 보호 입력의 접수가 503으로 보류됩니다. 이전 탐지판의 `conversation.run@v2` 작업과 새 탐지판의 `conversation.run@v3` 작업은 담당 워커가 사라져도 임대를 인수할 수 있는 호환 워커를 기다립니다. 최초 배정 때 해당 작업을 처리할 워커가 없거나 설정이 `api`이면 호환 API가 같은 정책으로 직접 실행합니다.

보호 정책을 중지하거나 되돌릴 때는 보호된 입력·실행·영수증을 유지하고 기존 보호 기록을 취급하는 API와 워커는 호환 버전으로 운영합니다. 배포 롤백으로 구버전 API나 스케줄러가 보호된 대기 입력과 기록을 열 수 있는 구성을 만들지 않습니다.

유형별 동작이나 답변 전체 보류를 처음 사용하기 전에는 모든 런 워커에 해당 설정을 읽는 버전이 배포됐는지 확인합니다. 일반 웹 입력이 대기 중이면 정책 전환 전에 처리를 마치는 편이 좋습니다. 보호를 켠 뒤 검사 이력이 없는 입력이 대기열 맨 앞에 있으면 그 대화의 배정이 멈춥니다. 대화 소유자는 ‘대기 메시지’에서 해당 항목을 삭제하고 ‘계속 실행’을 누른 뒤, 아직 필요한 요청을 새 메시지로 보내 현재 정책으로 검사받을 수 있습니다.

회사 가드레일 화면에서 합성 문장의 현재·변경 후 판정을 비교하고 저장할 수 있습니다. 관찰 결과는 회사 감사 화면에서 탐지 유형과 건수로 확인합니다. 필수 한국어 검사기가 보류 상태이면 설치 운영자가 ‘가드레일 모델’에서 준비 상태를 확인합니다. 회사 설정을 유지한 채 검사기를 복구하면 다음 상태 조회에 복구 결과가 반영됩니다.

필수 한국어 검사기의 주소와 모델 판이 같으면 인증 토큰을 교체해도 이미 마친 검사 결과는 유효하며, 다음 검사는 새 토큰으로 인증합니다. 기본 배포에서는 두 건을 동시에 검사하고, 여덟 건까지 최대 0.5초 동안 빈 자리를 기다립니다. 대기 한도나 검사 기한을 넘기면 503으로 보류합니다. 조회 중 검사기가 복구되면 열려 있는 채팅은 권한을 다시 확인한 뒤 현재 정책으로 가린 이력을 표시합니다.

일반 채팅의 대화 목록·상세·검색은 현재 회사 정책으로 판정한 제목을 표시합니다. 제목이 잘려 40자이고 `...`로 끝나면 민감값의 일부만 남았는지 판별할 수 없습니다. 강제 모드이거나 회사 필수 출력 규칙이 있으면 이 제목은 표시와 검색에서 제외합니다. 보호된 검색은 소유한 대화를 요청당 최대 100건씩 검사합니다. 더 오래된 결과는 목록의 더 보기로 이어서 찾을 수 있습니다.

### 11.1 워커 실행으로 바꾸기

1. `alembic upgrade head`로 마이그레이션을 적용합니다.
2. 런 워커(`python -m app.jobs.worker --types conversation.run,conversation.run@v2,conversation.run@v3,conversation.run@v4,conversation.run@v5,conversation.room.run@v1,conversation.room.run@v2,conversation.room.run@v3,conversation.room.run@v4,conversation.room.run@v5,conversation.room.run@v6,conversation.room.run@v7,trigger.run,agent_api.run`, Compose의 `run-worker`)를 먼저 올리고 하트비트를 확인합니다.
3. API 프로세스를 새 버전으로 교체합니다. 회사 동시 실행 한도는 모든 프로세스가 새 버전이 된 뒤에야 모든 입구에서 같은 기준으로 셉니다.

### 11.2 API 실행으로 되돌리기

1. API 배포에 `CHAT_RUN_EXECUTION=api`를 명시하고 다시 시작합니다. 새 런부터 API가 직접 실행합니다.
2. 런 워커는 남은 작업을 비울 때까지 그대로 둡니다. 아래 수가 0이 될 때까지 기다립니다(플랫폼 DB 역할로 실행).

   ```sql
   SELECT type, state, count(*) FROM jobs
   WHERE type IN ('conversation.run', 'conversation.run@v2', 'conversation.run@v3', 'conversation.run@v4',
                  'conversation.run@v5',
                  'conversation.room.run@v1', 'conversation.room.run@v2',
                  'conversation.room.run@v3', 'conversation.room.run@v4', 'conversation.room.run@v5',
                  'conversation.room.run@v6', 'conversation.room.run@v7', 'trigger.run', 'agent_api.run')
     AND state NOT IN ('succeeded', 'failed', 'canceled')
     AND run_after < '9999-01-01'
   GROUP BY type, state;
   ```

   `run_after = 9999-01-01`인 행은 승인을 기다리는 런이 잡아 둔 자리입니다. 장애가 아니므로 빼고 셉니다.
3. 대화 대기열도 함께 확인합니다. `conversation_run_inputs`의 `pending`, `conversation_run_steers`의 `pending`·`held`·`needs_review` 건수를 되돌리기 전후로 비교해 줄지 않은 건은 없는지 봅니다(10.4절의 조회 참고).
4. 백그라운드 서브에이전트를 쓰는 회사가 없을 때만 런 워커를 내립니다.

## 12. 환경 변수를 회사·조직 설정으로 옮기는 절차

v6부터 새 기능 설정은 환경 변수로 추가하지 않고 설정 등록부(`app/feature_settings.py`)에 둡니다. 기존 환경 변수를 옮길 때는 같은 순서를 따릅니다.

1. **설정 출처**: 등록부에 키, 계층(회사·조직·사용자), 테넌트 종류별 기본값, 상위 의존 관계를 적습니다. 환경 변수는 지우지 않고 설치 전체 긴급 정지(`stop_flag`)로 남깁니다.
2. **중복 적용 우선순위**: 긴급 정지가 꺼져 있으면 어떤 계층 값도 기능을 켜지 못합니다. 그다음은 회사 → 조직 → 사용자 순으로, 아래 계층은 위 계층이 허용한 범위 안에서만 고릅니다. 한도는 조직 값이 회사 상한을 넘으면 저장하지 않습니다.
3. **기존 사용자 보존(백필)**: 환경 변수로 켜서 쓰던 회사가 업그레이드 뒤 꺼지지 않게 하려면 마이그레이션에서 회사 설정에 값을 기록합니다(9.1절 i59 예). 기록하지 않기로 했다면 업그레이드 안내에 회사 관리자가 할 일을 적습니다(9.3절 예).
4. **재실행 가능성**: 백필 마이그레이션은 회사가 이미 저장한 값(켬·끔)을 바꾸지 않고, 다시 실행해도 결과가 같아야 합니다.
5. **원복**: 긴급 정지를 `false`로 바꾸면 화면 값과 관계없이 멈춥니다. 저장된 회사·조직 값은 지우지 않으므로 다시 켜면 이전 선택이 돌아옵니다.
6. **문서**: README의 환경 변수 표, `backend/.env.example`, 이 문서의 업그레이드 절을 함께 고칩니다.

## 13. Projects·Rooms 배포와 사용 중단

룸 작업을 처음 배포할 때는 설치 전체에 `PROJECTS_ROOMS_ENABLED=false`를 적용합니다. 개인 테넌트는 기본 설정에서 룸이 켜져 있으므로 회사 설정만으로는 배포 중 룸 생성을 막을 수 없습니다. Compose에서는 `backend/.env`에 값을 넣고 `docker compose up -d --force-recreate backend worker run-worker`로 새 환경 변수를 읽게 합니다.

1. `alembic upgrade head`로 스키마를 갱신하고 API 복제본과 스케줄러 리더를 포함한 모든 백엔드 프로세스를 새 버전으로 교체합니다. 이전 버전은 복구할 대기 입력을 조회할 때 룸 내부 대화를 개인 대화로 처리할 수 있습니다.
2. 워커 모드로 운영한다면 11.1절 명령으로 런 워커를 교체합니다. 룸 작업은 접수 때 저장한 보호 정책에 따라 유형이 정해집니다. 3-2에서 접수한 합성 작업은 보호를 끄면 `conversation.room.run@v1`, 보호를 켠 작업은 탐지판에 따라 v1은 `conversation.room.run@v2`, v2는 `conversation.room.run@v3`, 현재 v3은 `conversation.room.run@v7`입니다. 이전 배포에서 실행 작업으로 등록한 룸 텍스트는 `conversation.room.run@v4`로 마칩니다. 이미 v5로 접수한 룸 텍스트는 `conversation.room.run@v5`로 마칩니다. 새 룸 텍스트는 모든 정책 모드에서 실행을 접수할 때 `conversation.room.run@v6`으로 기록합니다. 이전 버전의 런 워커가 남아 있으면 새 에이전트 요청은 503을 반환합니다. 플랫폼 DB 역할로 아래 쿼리를 실행해 새 배포에 속한 런 워커가 룸 실행 유형 일곱 개를 모두 보고하는지 확인합니다.

   ```sql
   SELECT worker_id, heartbeat_at FROM job_workers
   WHERE heartbeat_at >= now() - interval '30 seconds'
     AND job_types::jsonb ?& ARRAY['conversation.room.run@v1', 'conversation.room.run@v2',
                                  'conversation.room.run@v3', 'conversation.room.run@v4',
                                  'conversation.room.run@v5', 'conversation.room.run@v6',
                                  'conversation.room.run@v7'];
   ```

3. 배포 상태에서 구버전 API와 스케줄러가 모두 종료됐는지 확인하고 `PROJECTS_ROOMS_ENABLED=true`를 적용합니다. 새 룸 실행은 접수 시점에 호환 워커가 없으면 API가 처리합니다. 이미 워커에 전달한 룸 작업은 호환 워커가 돌아올 때까지 기다립니다.

### 13.1 웹과 룸 텍스트 보호

`CONVERSATION_GATE_WEB_ENABLED`와 `CONVERSATION_GATE_ROOM_TEXT_ENABLED`의 기본값은 모두
`true`입니다. API와 두 워커에 같은 값을 적용합니다. 혼합 버전으로 교체 중이라면 업그레이드 전에
해당 경로를 명시적으로 꺼 두고 호환 워커를 확인한 뒤 다시 켭니다. 웹 스위치를 켜면 일반 AG-UI
실행 요청 본문은 기본 1 MiB로 제한됩니다. 별도 상한은 `CONVERSATION_GATE_AG_UI_MAX_BYTES`로 지정합니다.

회사에 채팅 보호 설정과 게시 기록이 모두 없으면 프로젝트 룸의 텍스트에
**강제 적용 · 해당 부분 가리기 · 원문 보관 금지**가 적용됩니다. 기존 회사도 같은 기준입니다.
일반 웹 채팅은 회사 관리자가 정책을 게시하면 적용합니다. 설치 전체에서 미설정 회사에도 자동 적용하려면
`CONVERSATION_GATE_WEB_DEFAULT_ENABLED=true`를 API와 워커에 동일하게 적용합니다. 기본값은 `false`입니다.
기본값을 되돌려도 명시적으로 게시된 회사의 보호 정책은 유지됩니다.
로컬 공통·한국어 규칙(`common`)을 사용하므로 외부 키나 별도 모델이 필요하지 않습니다.
기본값을 조회해도 회사 설정이나 버전을 덮어쓰지 않습니다. 과거 저장 원문을 소급 삭제하지 않습니다.
룸을 사용할 수 있는 회사와 구성원에게만 적용하며, 이 설정으로 룸 이용 권한을 추가하지 않습니다.

명시한 사용 안 함·관찰·강제 적용과 게시하지 않은 초안은 유지합니다. 웹 스위치가 꺼져 있을 때 만든
초안은 다시 켜도 대기 상태입니다. 설정 → 회사 → 가드레일에서 `web_ingress`, `web_output`,
`room_ingress`, `room_output`을 확인합니다. 관리자가 게시한 보호 정책은 웹 입력을 중지해도
기존 대화 읽기와 공개 링크에 적용됩니다. 룸 입력은 별도 스위치로 중지합니다.
보호 중인 일반 웹 채팅은 권한 확인된 첨부와 자료 인용을 지원합니다. 실행 중 보충 지시, 대기열 편집,
일부 도구 화면과 연결 복구 후 자동 재시도는 제한합니다. 구조화된 답변과 실행 기록도 일부 숨깁니다. 기존 대기열에 검사 증명이 없는 요청은 보류될 수 있습니다.
이전 동작이 필요한 회사는 관리자가 사용 안 함을 저장합니다. 공개 링크 접근도 함께 검토합니다.

게시된 웹 정책이 적용되는 대화의 공개 링크는 요청마다 본문과 제목을 다시 검사합니다.
텍스트 검사로 확인할 수 없는 실행 기록과 파일은 공개하지 않습니다. 기존 파일 주소도 404를 반환합니다.
회사 정책을 끄면 폐기하지 않은 링크의 고정 버전 파일을 다시 읽을 수 있으므로 영구 차단하려면 링크를 폐기합니다.
이전 배포에서 CDN에 저장된 응답은 별도로 삭제한 뒤 외부 주소에서 확인합니다.

필수 한국어 탐지기를
선택한 경우 해당 서비스가 준비돼 있어야 합니다. 룸 텍스트 설치를 다시 끄면 새 글과 수정은
일시 중지되고, 현재 권한이 있는 사용자의 기존 기록 조회에는 계속 회사 공개 정책이 적용됩니다.
파일 공개는 형식별 설치 상태를 따릅니다.

도구 연결 카드(`TOOL_CONNECTION_CARD_ENABLED`, 기본값 `true`)를 사용하면 룸 요청자에게 보내는 연결 대기 답에 `connection` 필드가 붙습니다. 이전 `packages/room-client`는 이 필드를 거절할 수 있습니다. 최신 웹과 Office 번들을 사용하고 열린 탭을 새로고침하세요(14.1절 3).

룸 내부 대화가 생긴 설치에서는 서비스를 되돌릴 때도 해당 대화를 식별하는 API와 스케줄러 버전을 유지합니다. 기능 사용만 중단할 때는 다음 설정을 사용합니다.

회사 정책이나 조직 설정에서 `projects.rooms`를 끄면 새 룸을 만들거나 기존 룸을 변경할 수 없습니다. 현재 열람 권한이 있는 사용자는 보관한 룸을 포함한 기록을 계속 읽을 수 있습니다. 기존 공유 권한 회수와 조직 탈퇴에 필요한 소유권 정산은 계속 처리됩니다.

보안 사고로 기록 열람도 중지해야 할 때는 `PROJECTS_ROOMS_ENABLED=false`를 모든 백엔드 인스턴스에 적용하고 재시작합니다. 목록·직접 조회·참여자·공유 API는 404를 반환합니다. 환경 변수의 기본값은 `true`입니다. 다시 `true`로 적용하면 저장된 회사·조직 설정과 현재 멤버 권한에 따라 접근이 복원됩니다.

## 14. 도구 연결 카드 켜기와 되돌리기 (`TOOL_CONNECTION_*`)

새로 설치하면 네 항목이 모두 켜집니다. API와 일반 워커, 실행 워커는 같은 기본값(`true`)을 사용합니다. Compose는 세 서비스에 같은 `backend/.env`를 전달합니다. 별도로 배포한 스케줄러에도 같은 설정을 적용하세요. 기존 파일의 명시적인 `false`는 그대로 유지됩니다. 설정을 바꾼 뒤에는 해당 프로세스를 모두 다시 시작합니다.

도구 연결에는 여전히 사용자 동의와 사용 권한이 필요합니다. 카드가 꺼지면 새 연결 대기와 실행 중 재연결도 멈춥니다. 도구 정보 블록은 독립적으로 끌 수 있습니다. 기존 대기와 실행에 저장된 정보는 14.2절을 따릅니다.

네 설정은 서버 전체에 적용됩니다. 회사·조직 설정 화면과 12절의 설정 등록부에는 나오지 않습니다. 중지할 때는 14.2절의 순서로 남은 대기도 확인합니다.

| 변수 | 켜면 바뀌는 동작 | 함께 켜야 하는 플래그 |
|------|------------------|-----------------------|
| `TOOL_CONNECTION_CARD_ENABLED` | 연결 문제로 거절한 응답에 연결 요구(`details.connection`)를 붙이고 연결 카드를 보여 줍니다. 연결을 쓸 수 없는 선택 도구(`required=false`)는 빼고 실행하고, 필수 도구의 토큰을 갱신하다 제공자나 네트워크 장애를 만나면 503 `CREDENTIAL_TEMPORARILY_UNAVAILABLE`로 답합니다. 예약 실행·트리거·외부 호출 API에도 적용됩니다. | — |
| `TOOL_CONNECTION_WAIT_ENABLED` | 연결을 마칠 때까지 요청을 기다리게 하고, 연결되면 서버가 이어서 실행합니다. | 카드 |
| `TOOL_CONNECTION_RUNTIME_ENABLED` | 실행 중에 만난 연결 문제(제공자의 401 등)를 같은 카드로 묻습니다. 대기 플래그도 켜져 있으면 연결된 뒤 이어서 실행합니다. | 카드 |
| `TOOL_MANIFEST_PROMPT_ENABLED` | 새 런의 지시에 도구 정보 블록을 붙이고, 에이전트 설정 화면에서 미리 보여 줍니다. 에이전트 만들기와 어시스턴트가 지침을 쓸 때는 도구 절을 빼고 업무 절차만 씁니다. | — |

격리된 로컬 앱에서 설정을 생략하고 아래 동작을 확인합니다. 기존 설치에서는 14.1절의 호환성 항목도 확인합니다.

1. API·워커와 웹·Office가 같은 버전인지 확인합니다. 전용 DB에는 최신 스키마를 적용합니다.
2. 필수 연결이 없으면 카드에서 연결할 수 있어야 합니다. 선택 도구만 사용할 수 없으면 해당 도구를 빼고 답한 사실을 알립니다.
3. 다른 탭에서 연결하면 대기한 요청을 한 번만 이어서 실행합니다. 취소하면 보낸 글이 입력창에 돌아오고 뒤의 요청을 처리합니다.
4. 실행 중 인증이 만료되면 연결 카드를 표시하고 재연결한 뒤 해당 실행을 이어갑니다.
5. 에이전트 설정에서 미리 본 도구 정보가 새 실행의 지시에 포함되는지 확인합니다.

대기 중인 화면의 조회 횟수(탭 하나 기준):

| 조회 | 간격 | 도는 동안 |
|------|------|-----------|
| 대기 한 건 읽기(GET `/api/conversations/{id}/tool-connection-waits/{wait_id}`) | 3초 | 대기 카드가 보이고 탭이 화면에 있을 때. 10분에 약 200회 |
| 대기열 읽기(GET `/api/conversations/{id}/run-inputs`), 입력을 꺼냈는지 확인 | 1초 | 대기에 묶이지 않은 입력이 대기열에 있을 때만. 대기에 묶인 입력은 빠집니다 |
| 대기열 읽기, 에이전트가 넣은 입력 확인 | 10초 | `INBOX_AGENT_SOURCES_ENABLED`가 켜져 있고 꺼낼 입력이 없을 때, 탭이 화면에 있을 때만. 활성 input·retry 대기가 대기열을 멈춘 동안에는 돌지 않습니다 |

대기가 풀리거나 끝나면 대기열을 한 번 다시 읽고, 서버가 입력을 꺼낼 때까지만 1초 조회를 돌립니다. checkpoint 대기는 대기열을 멈추지 않으므로 10초 확인이 그대로 돕니다. **[실배포]** 대기 GET은 열린 탭 수만큼 늘어나므로, 대기 플래그를 켠 뒤 API 요청 수와 응답 시간을 봅니다.

### 14.1 기존 설치의 연결 호환성

1. 지금은 선택 연결만 쓸 수 없어서 막히는 에이전트를 집계해 소유자에게 알립니다. 카드 플래그가 꺼져 있으면 선택 연결 행도 필수처럼 해석하므로, 연결이 없거나 쓸 수 없으면 요청이 거절됩니다(409 `credential_binding_required` 등). 플래그를 켜면 같은 요청은 그 도구 없이 답하고, 답 아래에 연결 없이 답했다고 알립니다.
   - 대상: `agent_tools`·`agent_mcp_tools`의 `required=false` 행 가운데 실행 계정의 연결을 쓸 수 없는 행이 있고, `required=true` 행은 모두 쓸 수 있는 에이전트입니다.
   - 하위 에이전트 링크(`agent_subagents`)가 `required=false`이면 그 하위 에이전트의 도구·MCP 행도 모두 선택 연결로 봅니다. 이런 하위 에이전트의 행을 쓸 수 없어서 막히는 루트 에이전트도 대상에 넣습니다.
   - 연결 확인: 사용자별 도구와 MCP 서버는 실행 계정의 `resource_credential_bindings` 행과 그 자격증명을, 공유 계정을 쓰는 도구와 서버는 지정된 자격증명을 봅니다. 자격증명이 없거나 `status`가 `active`가 아닌 연결을 셉니다. `auth_needed`인 연결은 실행할 때 토큰 갱신을 다시 시도하므로, 갱신이 다시 실패할 때만 막힙니다.
   - 실행 계정: 고정 실행 에이전트와 예약 실행·트리거는 에이전트 소유자, 사용자별 실행 에이전트는 그 에이전트를 쓰는 사용자(외부 호출 API는 키 소유자)입니다. 하위 에이전트도 같은 규칙을 따릅니다. 고정 실행 하위 에이전트는 그 소유자, 사용자별 실행 하위 에이전트는 호출한 사용자의 연결을 봅니다.
   - 운영 중인 에이전트와 그 에이전트의 예약 실행·트리거(`agent_triggers`) 목록을 함께 뽑아 보냅니다.
2. 외부 호출 API 사용자에게 변경을 먼저 안내합니다. 연결을 쓸 수 없는 선택 도구는 빼고 실행합니다. 필수 MCP 서버의 토큰을 갱신하다 제공자나 네트워크 장애를 만나면 지금의 422 `MCP_CREDENTIAL_AUTH_NEEDED` 대신 503 `CREDENTIAL_TEMPORARILY_UNAVAILABLE`로 답하므로(실행 전에 토큰을 갱신하는 내장 도구도 같습니다) 잠시 뒤 다시 호출하면 됩니다. 연결 문제로 거절한 응답에는 `error.details.connection`이 붙습니다([Agent API](agent-api.md#tools-that-need-a-connection)).
3. 이전 room-client가 연결 대기 답의 `connection` 필드를 거절하면 웹과 Office를 같은 버전으로 맞추고 브라우저 탭과 작업창을 새로고침합니다. 서버의 기록은 남습니다. 새 room-client는 필드가 있는 답과 없는 답을 모두 읽습니다.

### 14.2 되돌리기

되돌리기는 새 대기를 멈추는 일과 남은 대기를 처리하는 일로 나뉩니다. 남은 대기를 바로 끝내야 할 때와 카드 플래그를 끄기 전에는 다음 순서를 지킵니다. 시험 환경에서는 input·retry·checkpoint 대기를 하나씩 남겨 두고 1~3을 차례로 연습합니다.

1. **새 대기 멈추기**: 모든 API와 워커에 `TOOL_CONNECTION_WAIT_ENABLED=false`를 적용하고 다시 시작합니다. 새 요청은 대기 없이 연결 카드와 함께 거절되고 보낸 글이 입력창에 돌아옵니다. 이미 있는 대기는 연결·취소·만료(24시간)로 끝날 때까지 평소처럼 처리되고 카드도 보입니다. 그동안 활성 input·retry 대기는 그 대화의 대기열을 계속 멈춥니다. 확인: 아래 `--dry-run` 건수가 늘지 않는지, 남은 대기 하나를 연결하면 서버가 한 번 이어서 실행하는지, 다른 하나를 취소하면 대기열이 다시 도는지 봅니다.
2. **남은 대기 끝내기**: 서버와 같은 DB 설정을 쓰는 셸에서 남은 대기를 끝냅니다. `--dry-run`은 건수만 셉니다.

   ```bash
   cd backend
   uv run python scripts/release_tool_connection_waits.py --dry-run
   uv run python scripts/release_tool_connection_waits.py
   ```

   활성 대기는 모두 `released`(`continuation="rolled_back"`)로 끝나고, 행은 지우지 않습니다. 화면과 API는 이 대기를 보여 주지 않으므로 대기 카드가 남지 않습니다. 대기 플래그가 켜진 환경에서 실행하면 경고를 남기니, 플래그를 끈 뒤 다시 실행합니다. 확인: 다시 센 `--dry-run`이 0건인지, input 대기의 입력은 대기열이 다시 돌 때 연결 카드로 거절되고 새 대기를 만들지 않는지, retry 대기는 실패 말풍선의 연결 카드로, checkpoint 대기는 멈춘 실행의 연결 카드로 돌아가는지 봅니다.
3. **카드 끄기**: 필요하면 `TOOL_CONNECTION_CARD_ENABLED=false`를 적용합니다.

`TOOL_CONNECTION_RUNTIME_ENABLED`를 끄면 실행 중 대기를 새로 만들지 않고 실행 중 연결 문제를 이전처럼 처리합니다. 도구 실행 기록에 이미 남은 `auth_rejected` 상태는 그대로 읽습니다.

이전 릴리스로 코드를 되돌릴 때는 먼저 위 순서로 플래그를 끄고 남은 대기를 끝냅니다. 복구 다이제스트 v2로 고정된 실행 가운데 갱신할 수 있는 OAuth 도구를 쓰는 실행(하위 에이전트 포함)은 이전 버전 워커가 이어받으면 `recovery_policy_changed`로 멈춥니다.

`TOOL_MANIFEST_PROMPT_ENABLED`를 끄면 새 런에는 도구 정보 블록이 붙지 않습니다. 블록을 이미 저장한 런은 복구하거나 재개할 때도 같은 블록을 씁니다. 플래그를 켜 둔 동안 만들거나 고친 지침에는 도구 절이 없으니, 필요하면 에이전트 만들기나 어시스턴트로 지침을 다시 만듭니다.

### 14.3 지표

켜는 동안 로그의 `metric=tool_connection_requirement` 줄로 사유별 연결 요구 수를 봅니다. 줄마다 `phase`, `reason`, `required`, `resource_type`, `fixable_by` 코드만 남기고 이름·ID·토큰은 남기지 않습니다. 연결 문제로 거절하거나 대기를 연 요청은 요구마다 한 줄, 선택 도구를 빼고 시작한 런은 뺀 도구마다 한 번 셉니다. 실행 도중 연결 문제로 멈춰 대기를 연 런도 대기를 저장할 때 요구마다 한 줄(`phase=in_run`) 셉니다. 대기를 다시 확인하거나 취소해도 더 세지 않고, 저장이 되돌려지면 세지 않습니다. 재개 런은 처음 런이 뺀 도구를 다시 한 번 셉니다.

### 14.4 스키마 올리기와 되돌리기

기존 설치도 `alembic upgrade head`로 최신 리비전까지 올립니다. 이 기능의 초기 빌드로 `i106_tool_connection_waits`를 적용한 DB에는 `ix_tool_conn_wait_input`·`ix_tool_conn_wait_source_run` 인덱스가 없는데, 그 사이에 있는 `i113_tool_conn_wait_indexes`가 이 인덱스를 만들고 이미 있으면 그대로 둡니다.

다음 절차는 `i117_feature_defaults`에서 시작하는 이전 버전에만 해당합니다. 이후 리비전의 실행·비용·설치 기록이 있는 DB에는 적용하지 마세요. 먼저 위의 기능 기본값 원복 절차에 따라 `i116_merge_docs_wait_indexes`까지 내립니다. 병합 버전에서는 Alembic이 상대 단계의 방향을 정하지 못해 `alembic downgrade -1`이 `Ambiguous walk`로 멈추므로, 내려갈 때는 대상 버전을 이름으로 지정합니다. 스키마까지 이전 릴리스(`i115_document_spend_merge`)로 되돌릴 때는 이 릴리스의 코드에서 다음을 실행합니다.

```bash
cd backend
uv run alembic downgrade i106_tool_connection_waits
uv run alembic downgrade i106_tool_connection_waits@-1
uv run alembic current
```

- 첫 명령은 도구 실행 기록에 `auth_rejected`가 하나라도 있으면 거부합니다. 이전 제약이 이 기록을 받아들이지 못하므로, 이런 기록이 생긴 설치는 스키마를 되돌리지 않습니다. 마치면 `alembic current`에 `i106_tool_connection_waits`와 `i115_document_spend_merge` 두 줄이 보이고, `credentials.connection_kept_at` 열은 지워집니다.
- 두 번째 명령은 활성 대기(`waiting`·`verifying`·`continuing`)가 있으면 거부하므로 14.2의 순서로 남은 대기를 먼저 끝냅니다. 끝난 대기 행은 테이블과 함께 지워집니다. 마치면 `alembic current`는 `i115_document_spend_merge` 한 줄입니다.
- 거부된 명령은 아무것도 바꾸지 않습니다. 원인을 정리한 뒤 같은 명령을 다시 실행합니다.

### 14.5 기본 도구·조직 검색·MCP·설치

개인과 회사 모두 새 요청의 기본 도구를 사용할 수 있습니다. API와 워커에서 같은 설정을 사용하세요. 이미 저장된 명시적 제한과 기존 요청의 도구 버전은 유지됩니다.

- `BASIC_TOOLS_V2=true`가 기본입니다. 상대 날짜는 요청 시점과 시간대를 기준으로 해석합니다. 계산기만 중지하려면 `CALCULATOR_DISABLED=true`를 적용합니다.
- `RESEARCH_COMPANY_KEYS`와 `RESEARCH_TAVILY_ENABLED`는 기본으로 켜집니다. 새 조직은 승인한 검색 제공자가 없고 남은 호출 수도 0입니다. 조직 관리자가 조직 설정에서 리서치 검색 제공자와 월 호출 한도를 지정해야 합니다. SearXNG는 고정 HTTPS 주소가 필요합니다.
- Tavily는 회사 관리자가 회사 설정의 **Tavily 검색 키**에서 대상 조직에 공유한 키와 양수인 크레딧당 USD 단가를 지정해야 합니다. 키가 없거나 사용을 중지하면 환경 변수의 키로 대체하지 않습니다. 연결 시험도 비용 동의가 필요합니다. 전체 리서치 검색을 중지하려면 `RESEARCH_COMPANY_KEYS=false`, Tavily만 중지하려면 `RESEARCH_TAVILY_ENABLED=false`를 적용합니다.
- 일반 웹 검색과 본문 가져오기는 별도 정책입니다. 기본값은 각각 꺼짐이고 본문 월 한도는 0입니다. 이 정책을 저장해도 리서치 검색 권한이나 비용 한도는 늘지 않습니다.
- 로컬 프로세스는 기본으로 MCP 서버에 직접 연결합니다. Docker Compose는 기본으로 게이트웨이를 사용합니다. 게이트웨이에는 실행 주소와 서명용 비밀값이 필요합니다. 두 경로 모두 연결 권한과 사용자 승인을 확인합니다.
- `TOOL_INSTALLATION_V2`는 기본으로 켜져 있습니다. 새 형식의 스킬과 에이전트는 설치·업데이트 전에 포함할 항목, 연결 계정과 허용 작업을 확인합니다. 선택 항목을 빼거나 연결을 바꾸면 새 계획에 동의해야 합니다. 버전이나 계정 상태가 달라지거나 15분이 지나면 다시 시작하세요.
- 스킬은 반입 검사와 설치 확정을 마쳐야 합니다. 검사 도구가 준비되지 않았거나 결과가 보류·만료되면 해당 스킬을 포함한 설치를 중지합니다. 설치 동의로 명령 실행이나 유료 평가를 승인하지 않습니다.
- `TOOL_INSTALLATION_V2=false`로 중지하면 새 형식의 설치·갱신과 해당 설계도에서 에이전트 만들기를 차단합니다. 기존 형식에는 조직의 반입 정책을 계속 적용합니다. 이미 검사 대상인 버전을 구형 경로로 대신 설치할 수 없습니다.

## 15. 로그인 단위 로그아웃 전환

1. i108과 i109를 먼저 적용합니다. 운영에서 `AUTH_SID_CUTOVER_AT`을 지정하지 않아도 새 로그인과 갱신에 SID를 발급합니다. 기존에 발급된 SID 없는 토큰은 만료까지 허용합니다. 해당 구형 접근 토큰은 기기별 즉시 폐기가 불가능합니다. 개발 환경의 기본값은 0입니다. 신규 설치는 과거 로그인이 없으면 0으로 시작할 수 있습니다.
2. 기존 설치에서 명시적인 전환 시각을 사용한다면 모든 API와 워커를 새 버전으로 교체합니다. 미래에 지정한 전환 시각은 그대로 유지되며 그 시각까지는 구형 발급이 계속됩니다. 발급과 갱신을 잠시 멈춰 처리 중인 요청을 비웁니다. 시계를 동기화하고 마지막 구형 발급 초 다음의 시각 T0를 정합니다. 모든 인스턴스에 같은 UTC Unix 초를 지정하고 T0가 지난 뒤 발급을 재개합니다. 재시작해도 값을 유지합니다.
3. 로그인·가입·SSO·갱신마다 세 토큰의 sid 일치와 DB 연결을 검증합니다. T0 이후 구형 발급이 있으면 발급을 중단하고 해당 서버를 교체합니다. 전환 기록에는 마지막 구형 발급 시각, T0, 실제 접근·CSRF·갱신 수명, 종료 시각과 공지 근거를 남깁니다. 토큰과 로그아웃 헤더 값은 기록하지 않습니다.
4. 구형 접근과 CSRF는 각 만료와 T0 + 접근 수명 중 먼저 도래하는 시점에, 구형 갱신은 만료와 T0 + 갱신 수명 중 먼저 도래하는 시점에 차단됩니다. 기본 수명은 접근 60분, 갱신 30일입니다. 이 기간에는 수명을 늘리거나 T0를 옮기지 않습니다. 구형 접근은 즉시 폐기할 수 없습니다. 전체 재로그인을 공지하고 즉시 차단하는 설치는 모든 인스턴스에 0을 지정합니다.
5. 두 브라우저에서 A의 쿠키와 Bearer, 스트림 재접속만 거부되고 B의 갱신과 작업 재개가 유지되는지 확인합니다. 실제 유예 종료 후에도 sid 검사를 유지합니다. 구형 NULL 행은 보존 기간과 참조를 점검한 뒤 정리합니다. 로그인 오류 시 발급 경로와 재로그인을 복구하고 sid 검사가 없는 버전으로 돌아가지 않습니다.

회사 OIDC 로그아웃은 기본으로 꺼져 있습니다. 제공자에 첫 번째 웹 출처의 HTTPS `/login`을 복귀 주소로 등록하고 스테이징에서 로그아웃 후 재인증을 확인한 연결만 켭니다. 같은 발급자 출처의 종료 주소를 사용할 수 없거나 연결이 바뀌면 몰디 로그아웃만 완료됩니다. 장애 시 해당 연결의 옵션을 끕니다.

## 문서 편집과 변환 설정

문서 읽기와 버전 관리는 편집 엔진 없이도 기본으로 켜진다. 편집과 변환은 설치한 엔진 묶음의 검증 결과에 따라 사용할 수 있다. 아래 항목 중 중지할 기능만 골라 API와 워커 환경에 동일하게 지정한다. 자동 판정으로 돌아가려면 해당 항목을 제거하고 API와 워커를 다시 시작한다.

```dotenv
DOCUMENT_EDITOR_ENABLED=false
DOCUMENT_SLIDE_CHARTS_ENABLED=false
DOCUMENT_SHEET_CHARTS_ENABLED=false
DOCUMENT_WORD_IMPORT_ENABLED=false
DOCUMENT_HANGUL_IMPORT_ENABLED=false
DOCUMENT_HANGUL_PDF_ENABLED=false
```
