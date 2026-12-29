# Docker 빠른 시작

저장소를 clone한 뒤 명령 하나로 Moldy 전체(DB, OpenFGA, 스킬 실행 샌드박스, 가드레일 한국어 모델, 백엔드, 프론트엔드)를 로컬에 띄우는 방법입니다.
`.env` 파일을 만들거나 고치지 않아도 됩니다. 개발용 구성이므로 운영 설치는
[운영 환경 셋업](operator-setup.md)과 [조직·권한 운영 가이드](org-authz-operations.md)를 따릅니다.

## 1. 실행

필요한 것은 Docker(Compose v2 포함)뿐입니다. 저장소 루트에서 실행합니다.

```bash
docker compose up -d --build
```

처음에는 이미지 빌드 때문에 몇 분 걸립니다. 모든 서비스가 준비될 때까지 기다리려면 `--wait`를 붙입니다.

```bash
docker compose up -d --build --wait
docker compose ps
```

## 2. 무엇이 뜨는가

서비스는 아래 순서로 올라갑니다. 앞 단계가 healthy이거나 정상 종료(`exit 0`)해야 다음 단계가 시작됩니다.

| 서비스 | 종류 | 하는 일 |
|--------|------|---------|
| `postgres` | 상시 | Moldy DB. PostgreSQL 16에 pgvector 0.8.1을 넣은 이미지(`docker/postgres`, `moldy-postgres:local`)를 빌드해 씁니다 |
| `openfga-postgres` | 상시 | OpenFGA 전용 DB. 호스트 포트 없음 |
| `openfga-migrate` | 1회 | OpenFGA 스키마 마이그레이션 |
| `openfga` | 상시 | 권한 판정 서버. 호스트 포트 없음 |
| `init-secrets` | 1회 | `ENCRYPTION_KEYS`, `JWT_SECRET`, `SKILL_SANDBOX_API_KEY`, `STORAGE_S3_*` 키, `MCP_RUNTIME_TOKEN_SECRET`을 `moldy_runtime`에, 앱 DB 비밀번호를 `app_db_secret`에 저장. 두 번째 실행부터는 기존 값을 재사용하고 파일에 없는 키만 추가 |
| `skill-sandbox-image` | 1회 | 스킬 샌드박스가 쓰는 이미지 `moldy-skill-sandbox:local`을 빌드(Python 3.12, Node 26.15.1, skill-node 패키지, curl, git) |
| `sandbox-egress-image` | 1회 | 스킬 컨테이너의 외부 통신 정책을 적용하는 OpenSandbox 이미지를 빌드하고 이 프로젝트에서 사용할 이미지 ID를 확정 |
| `opensandbox` | 상시 | 스킬 실행 샌드박스 서버(OpenSandbox). 호스트 포트 없음. 아래 "스킬 실행 샌드박스" 참고 |
| `pii-model-fetch` | 1회 | 가드레일 한국어 모델(schift-ko-pii-v7, 고정 리비전)을 `pii_model` 볼륨에 내려받음. 이미 있으면 재사용. 받지 못해도 `Exited (0)`으로 끝남 |
| `pii-detector` | 상시 | 한국어 개인정보 탐지 모델 서비스. 모델을 읽으면 `healthy`이며 호스트 포트는 열지 않습니다. 기본 채팅 보호는 모델 없이도 로컬 규칙으로 작동합니다 |
| `migrate` | 1회 | `ensure_app_role.py`로 앱 역할을 준비한 뒤 이관 계정으로 `alembic upgrade head` 실행 |
| `authz-bootstrap` | 1회 | `python -m app.authz.cli bootstrap`으로 store와 모델을 준비하고, store ID와 model ID를 `moldy_runtime` 볼륨에 고정 |
| `backend` | 상시 | FastAPI(uvicorn). `GET /api/health`로 상태 확인 |
| `run-worker` | 상시 | 웹 채팅, 예약·즉시 실행, 외부 Agent API의 대기형·스트리밍 호출을 실행합니다. |
| `worker` | 상시 | 백그라운드 작업 실행기(`python -m app.jobs.worker`). 문서 색인처럼 오래 걸리는 작업을 대기열에서 꺼내 실행합니다 |
| `mcp-runtime` | 상시 | MCP 게이트웨이이자 Moldy가 정의하는 MCP 서버의 공용 런타임(`mcp-runtime/`). 외부 MCP 서버 호출은 모두 이 서비스의 relay를 거칩니다. 백엔드가 서명한 실행 토큰이 있어야 호출됩니다. 호스트 포트 없음. 아래 "MCP 게이트웨이와 도구 검토" 참고 |
| `s3` | 선택 | `--profile s3`로만 뜨는 S3 호환 저장소(SeaweedFS). 아래 "설치 프로필과 시스템 구성" 참고 |
| `opensearch` | 선택 | `--profile search`로만 뜨는 OpenSearch + Nori 한국어 분석기. 기억 검색의 낱말 분석에만 씁니다(색인과 기억 내용은 두지 않음). 켜려면 `OPENSEARCH_URL=http://opensearch:9200`. 없으면 조사·어미 목록으로 대신합니다 |
| `frontend` | 상시 | Next.js |

1회성 서비스는 `docker compose ps -a`에서 `Exited (0)`으로 보이면 정상입니다.

### 스킬 실행 샌드박스

스킬 스크립트(`execute_in_skill`)는 격리된 컨테이너(`sandbox-…`)에서 실행됩니다. 백엔드 컨테이너의 비밀 값과 다른 사용자 파일에 닿지 않고, 네트워크는
스킬이 `requires_network`를 선언했을 때만 외부로 열립니다(내부 주소는 항상 차단). 설계와 실측은
[skill-sandbox-docker.md](design-docs/skill-sandbox-docker.md)에 있습니다.

- `opensandbox`는 Docker 소켓(`/var/run/docker.sock`)으로 샌드박스 컨테이너를 만듭니다. 즉 이
  서비스는 Docker 호스트를 제어할 수 있습니다.
- 처음 기동할 때 OpenSandbox 이미지(`opensandbox/execd`, `opensandbox/egress`, 합쳐 약 730 MB)를
  받으므로 몇 분 더 걸립니다.
- 기본 스킬 이미지에는 실행 도구가 미리 설치됩니다. 개인용 로컬 Docker에서 작업공간 재사용이 허용되면 채팅 워커가 기본으로 빈 환경 한 개를 준비합니다. 승인된 대화에 한 번만 배정하며, 이미 사용한 환경은 풀로 돌려보내지 않습니다. 미리 준비하는 기능만 끄려면 `GOAL_SANDBOX_WARM_POOL_ENABLED=false docker compose up -d run-worker`를 실행합니다.
- 플랫폼 관리자는 개인용 Docker에서 **설정 → 시스템 구성 → 샌드박스 관리**로 들어가세요. 샌드박스 실행, 대화 작업공간 재사용, 웜 풀, 수량과 시간을 조절할 수 있습니다. **샌드박스 설정 저장**을 누르면 새 요청부터 반영됩니다. **기본값 불러오기** 후 저장하면 설치 기본값으로 복원됩니다. 기존 설치는 처음 한 번 `docker compose up -d --build opensandbox backend run-worker frontend`로 갱신해야 합니다.
- **빈 예비 환경 모두 정리**는 배정되지 않은 환경만 정리합니다. 대화 파일을 유지하고 다음 작업공간 사용까지 예비 환경 보충을 멈춥니다. 보존 시간을 줄이는 경우에는 기한이 지난 대화의 중간 파일이 정리될 수 있습니다.
- 개인용 Docker는 프로젝트마다 샌드박스를 기본 8개까지 유지합니다. 생성 중이거나 일시정지한 환경도 포함합니다. 예비 환경을 만들 때는 새 요청을 위해 한 자리를 남깁니다. 상한에 도달해도 이미 배정된 환경에 재연결할 수 있습니다. 새 환경이 필요한 요청은 자리가 생긴 뒤 다시 실행하세요.
- 10분간 작업공간을 쓰지 않으면 빈 예비 환경을 정리합니다. 다음 사용 때 다시 준비합니다. 상한과 유휴 시간은 각각 `SKILL_SANDBOX_MAX_COUNT`와 `GOAL_SANDBOX_WARM_POOL_IDLE_SECONDS`로 조절할 수 있습니다. [설정과 적용 방법](design-docs/skill-sandbox-docker.md#7-대화별-작업환경-재사용)을 참고하세요.
- 이미지를 갱신할 때는 진행 중인 스킬이 끝난 뒤 `docker compose up -d --build opensandbox backend run-worker`로 함께 갱신합니다. 빌드용 컨테이너만 따로 교체하면 실행 중인 서버가 이전 이미지 ID를 계속 참조해 새 환경을 만들지 못할 수 있습니다.
- API와 런 워커는 기동할 때 OpenSandbox의 상태를 확인합니다. 운영 화면은 인증된 관리 API 조회 결과를 표시합니다. 장애 중에는 격리 실행이 실패합니다. 공유 작업 폴더가 필요한 `openwiki`는 격리 실행을 지원하지 않습니다.
- 개인용 로컬 Docker에서 조건을 충족한 오프라인 스킬은 기본으로 같은 대화에서 각자의 환경을 재사용합니다. 회사와 운영 환경에는 실측 자료와 조직 허가가 필요합니다. [재사용 조건](design-docs/skill-sandbox-docker.md#7-대화별-작업환경-재사용)을 충족하지 못하면 호출마다 새 환경을 씁니다.
- 끄려면 `SKILL_SANDBOX_ENABLED=false docker compose up -d`. 그러면 예전처럼 백엔드 컨테이너
  안에서 스크립트를 실행합니다.

### 가드레일 한국어 모델

기본 Docker 스택은 이름·주소 등 한국어 개인정보를 탐지하는 `pii-detector`를 띄웁니다.
`docker compose ps pii-detector`의 `healthy`는 탐지 서비스가 모델을 읽고 `/healthz`에
응답한다는 뜻입니다. 채팅에 보호가 적용됐는지는 [회사 정책의 경로별 상태](#웹-채팅과-프로젝트-룸의-텍스트-보호)에서 확인합니다.

- `pii-model-fetch`가 처음 기동할 때 Hugging Face에서 고정 리비전의 파일 6개(약 160 MB)를 받고
  sha256을 확인합니다. 서비스는 그 해시와 맞는 파일만 읽습니다.
- 다운로드가 실패해도 `pii-model-fetch`는 정상 종료해 스택이 기동할 수 있습니다. 모델을 읽지 못한
  `pii-detector`의 `/healthz`는 503을 반환합니다.
- Hugging Face에 접속할 수 없는 망에서는 받아 둔 폴더를 넣고 다시 시작합니다.

  ```bash
  for f in config.json model.safetensors modeling_lfm2_bidirectional.py schift_heads.json \
           tokenizer.json tokenizer_config.json; do
    docker compose cp <받아 둔 폴더>/$f pii-model-fetch:/models/schift-ko-pii-v7/$f
  done
  docker compose restart pii-detector
  ```

- 이미지(약 1.6 GB)는 PyTorch CPU 인덱스(`download.pytorch.org`)에서 torch를 받습니다. TLS를
  검사하는 사내망이면 루트 `.env`에 `MOLDY_BUILD_EXTRA_CA=<회사 CA 파일 경로>`를 넣습니다. 이
  CA는 빌드 중 설치에만 쓰고 이미지에 남기지 않습니다.
- Compose에서 백엔드와 런 워커의 기본 모델 주소는 `http://pii-detector:8095`입니다. 운영자는
  **설정 → 가드레일 모델**(`/settings/guardrail-model`)에서 모델 사용 여부와 주소를 바꾸고 연결을
  시험할 수 있습니다. 저장한 값이 환경 변수보다 우선합니다. 화면에서 **기본값으로 되돌리기**를 누르면
  환경 변수 값이 적용됩니다. 환경 변수로 모델 접속을 끄려면 루트 `.env`에서
  `GUARDRAIL_PII_MODEL_URL`을 빈 값으로 지정하거나 `GUARDRAIL_PII_MODEL_URL= docker compose up -d`를
  실행합니다.
- 처리 시간: Apple Silicon의 Docker Desktop에서 문서당 약 60 ms(스레드 1개, 동시 2건)입니다.

### 웹 채팅과 프로젝트 룸의 텍스트 보호

회사에 **채팅 입력·출력 보호** 설정과 게시 기록이 모두 없으면 룸에
공통·한국어 규칙을 통한 자동 가림과 원문 보관 금지가 기본 적용됩니다. 기존 회사에도 같은 기준을 적용합니다.
일반 웹 채팅은 회사 관리자가 게시하면 적용합니다. 미설정 회사에도 자동 적용하려면 API와 워커에서
`CONVERSATION_GATE_WEB_DEFAULT_ENABLED=true`를 설정합니다. 기존 선택과 미게시 초안은 유지합니다.
보호 중에는 실행 중 지시, 대기열 수정과 일부 도구 화면에 제한이 생깁니다. 보호 정책이 적용되는 공유 링크에서는 파일과 실행 기록을 공개하지 않습니다.

1. 기존 설치에서는 모든 API와 워커를 호환 버전으로 갱신합니다. `backend/.env`에
   `CONVERSATION_GATE_WEB_ENABLED=false` 또는 `CONVERSATION_GATE_ROOM_TEXT_ENABLED=false`가
   있으면 해당 설정이 유지됩니다. 사용하려는 경로의 값을 `true`로 바꾸거나 해당 줄을 지우고
   `docker compose up -d --force-recreate backend worker run-worker`로 반영합니다.
2. **설정 → 회사 → 가드레일**(`/settings/company/guardrails`)에서 회사별로
   **사용 안 함**, **관찰**, **강제 적용**을 선택해 저장할 수 있습니다. 이전에 저장만 해 둔 초안은 자동으로 게시되지 않습니다.
   관찰은 탐지 건수를 기록하고, 강제 적용은 정책에 따라 개인정보를 가리거나 메시지·답변을 차단합니다.
   회사의 필수 규칙은 두 모드에서 우선합니다. 화면의 경로별 상태에서 일반 웹 채팅과 룸의 입력·출력이
   의도한 모드인지 확인합니다.

**필수 검사기**의 **공통·한국어 규칙**(`common`)은 로컬 ko-pii 규칙을 사용합니다.
**설치 내부의 한국어 모델로 검사**(`kr_model`)를 선택한 텍스트 보호 정책은 모델을 사용할 수 없거나
검사에 실패하면 해당 처리를 보류합니다.
에이전트 실행에 적용하는 가드레일은 회사 정책과 에이전트 설정으로 정합니다. 이 실행 가드레일에서
한국어 모델을 보조 탐지기로 사용할 경우 모델에 연결할 수 없으면 한국어 규칙으로 대신 검사합니다.
혼합 버전 배포 및 롤백 절차는 [운영 환경 셋업](operator-setup.md)의 11절과 13절을 참고합니다.

### 설치 프로필과 시스템 구성

설치 프로필은 이 설치가 어떤 구성 요소를 갖춰야 하는지 정합니다. 루트 `.env`의
`INSTALL_PROFILE`로 고르고, 기본값은 `minimal`입니다. 프로필은 기대치일 뿐 서비스를 켜거나 끄지
않습니다. 운영자는 **설정 → 시스템 구성**(`/settings/system-status`)에서 각 구성 요소를 실제로
호출해 본 결과를 프로필 기준으로 봅니다. 필수 요소가 꺼졌거나 응답하지 않으면 "문제", 권장 요소면
"주의"입니다.

| 프로필 | 필수 | 권장 |
|--------|------|------|
| `minimal` 최소 단일 서버 | DB, worker, 파일 저장소(로컬 볼륨 가능) | pgvector |
| `external_api` 외부 모델 API | 위와 같음 | pgvector, MCP 런타임 |
| `gpu` 사내 GPU | 위와 같음 | pgvector, MCP 런타임, 한국어 개인정보 모델 |
| `kubernetes` Kubernetes 격리 | 위에 더해 S3 호환 저장소, pgvector, MCP 런타임, 스킬 격리 실행 | |
| `airgapped` 망 분리 | 위에 더해 pgvector | MCP 런타임, 한국어 개인정보 모델, 스킬 격리 실행 |

프로필별 CPU, GPU, RAM, 저장소 예산은 측정한 뒤 정합니다(기획서 D49).

파일 저장소는 기본이 로컬 볼륨(`STORAGE_BACKEND=local`)입니다. 서버 여러 대가 파일을 함께 써야
하면 S3 호환 저장소로 바꿉니다.

```bash
STORAGE_BACKEND=s3 docker compose --profile s3 up -d    # 함께 든 SeaweedFS 사용
```

회사 저장소(Ceph RGW, MinIO, 클라우드 S3)를 쓰려면 `STORAGE_S3_ENDPOINT_URL`, `STORAGE_S3_BUCKET`,
`STORAGE_S3_ACCESS_KEY_ID`, `STORAGE_S3_SECRET_ACCESS_KEY`를 지정하고 `--profile s3`는 뺍니다.
지금은 새 저장소 계층만 이 설정을 따르고, 기존 첨부와 산출물 파일은 아직 로컬에 둡니다(B3에서 전환).

### MCP 게이트웨이와 도구 검토

기본 설정(`MCP_GATEWAY_ENABLED=true`)에서는 백엔드가 외부 MCP 서버에 직접 접속하지 않습니다.
에이전트의 도구 호출, MCP Apps 후속 호출과 자원 읽기, 도구 탐색, 연결 테스트, 상태 점검, MCP 서버의
OAuth 메타데이터 조회가 모두 `mcp-runtime`의 relay(`/relay/...`)를 거칩니다.

- 서버 주소와 인증 헤더는 요청마다 새로 서명한 relay 토큰 안에 암호화되어 전달됩니다. relay는 그 실행이
  고른 도구만 호출하게 하고, 그 밖의 `tools/call`은 서버에 보내지 않고 거절합니다.
- 리다이렉트는 따르지 않습니다. 자격 증명이 있는 연결은 https만 씁니다(`CREDENTIAL_HTTP_ALLOWED_HOSTS` 예외).
- 도구를 호출하려면 HTTP 또는 SSE 서버를 등록하세요. `stdio`는 지원하지 않습니다.
- 중계는 공인 주소에만 연결합니다. 등록된 이름을 조회한 결과에 로컬 또는 사설 주소가 하나라도 포함되면
  연결을 거부합니다. 사내 MCP 서버를 쓰려면 `backend/.env`의 `OUTBOUND_PRIVATE_ALLOWED_HOSTS`에 호스트를 쉼표로
  구분해 넣고 `backend`, `worker`, `run-worker`를 다시 만드세요. `APP_ENV=dev`에서 비워 두면 `localhost`, `127.0.0.1`,
  `host.docker.internal`을 허용합니다. 이때는 MCP 서버를 등록할 수 있는 사람이 중계를 통해 도커 호스트의
  포트에도 요청할 수 있으므로, 여러 사람이 함께 쓰는 설치에서는 실제로 쓰는 호스트만 적으세요. 운영 설치에서는
  루트 `.env`에 `APP_ENV=production`을 넣습니다. `backend/.env`에 적으면 Compose의 기본값 `dev`가 우선합니다.
  이때 함께 필요한 값은 [운영 환경 셋업](operator-setup.md#1-필수-환경-변수)에 있습니다.
- 중계는 링크 로컬과 메타데이터 주소를 목록에 넣어도 연결하지 않습니다. 같은 목록을 쓰는 HTTP 요청 도구와
  `MCP_GATEWAY_ENABLED=false`일 때의 직접 연결에는 이 제한이 없으므로 메타데이터 주소를 목록에 넣지 마세요.
- 허용하지 않은 서버의 등록 정보는 보존되고, 연결 테스트에서 이유를 보여 줍니다.
- `mcp-runtime`이 응답하지 않으면 MCP 호출은 실패합니다. 직접 접속으로 대신하지 않습니다. 끄려면
  `MCP_GATEWAY_ENABLED=false docker compose up -d`입니다.
- 새로 발견된 도구는 "검토 대기"로 들어가고, 서버 관리자가 서버 상세에서 승인해야 에이전트에 연결됩니다.
  이미 승인된 도구의 설명이나 입력 형식, 주석이 바뀌면 바뀐 버전이 검토 대기로 표시됩니다.
  검토 중인 도구의 실행은 보류됩니다. 승인과 거절은 감사 기록(`mcp_tool.review`)에 남습니다. MCP 도구 호출 하나하나의
  판정도 감사 기록(`mcp.tool_call`)에 남습니다.

## 3. 접속 주소

| 대상 | 기본 주소 |
|------|-----------|
| 웹 UI | http://localhost:3000 |
| API | http://localhost:8001 (Swagger: http://localhost:8001/docs) |
| PostgreSQL | `localhost:5432`, 계정·비밀번호·DB 모두 `moldy` |

## 4. 첫 로그인

새 설치에서는 백엔드가 준비된 뒤 아래 명령으로 첫 운영자 계정을 만듭니다. 예시 이메일과 이름을
바꿔 실행하고, 터미널에서 비밀번호를 두 번 입력합니다.

```bash
docker compose run --rm backend uv run --no-sync python -m app.seed.first_operator \
  --email operator@example.com --name "첫 운영자"
```

백엔드 명령은 `docker compose run --rm backend …`로 실행합니다. `docker compose exec`는 비밀값과
DB 비밀번호를 읽는 시작 스크립트를 거치지 않아 설정 오류로 끝납니다.

계정을 만들었으면 http://localhost:3000/login 에서 로그인합니다. 일반 사용자의 이메일 가입 인증과
비밀번호 재설정을 사용하려면 [운영 가이드](operator-setup.md)에 따라 공개 주소와 테스트 수신 주소를
지정하고 **설정 → 시스템 자격증명 → 계정 메일**에서 Resend 발송을 활성화합니다.

LLM을 쓰려면 운영자로 로그인한 뒤 Credentials 화면에서 API 키를 등록합니다(ADR-013).

API 키 없이 채팅 화면을 시험하려면 키가 필요 없는 scripted 모델을 켭니다(개발 전용,
`APP_ENV=production`에서는 무시).

```bash
MOLDY_DEMO_SCRIPTED_MODEL=true docker compose up -d
```

## 5. 포트 바꾸기

5432·8001·3000을 다른 프로그램이 쓰고 있으면 환경 변수로 호스트 포트를 바꿉니다. 루트 `.env`에
적어 두거나 명령 앞에 붙입니다.

```bash
MOLDY_POSTGRES_PORT=15432 MOLDY_BACKEND_PORT=18001 MOLDY_FRONTEND_PORT=13000 \
  docker compose up -d --build
```

| 변수 | 기본값 | 대상 |
|------|--------|------|
| `MOLDY_POSTGRES_PORT` | `5432` | PostgreSQL |
| `MOLDY_BACKEND_PORT` | `8001` | 백엔드 API |
| `MOLDY_FRONTEND_PORT` | `3000` | 웹 UI |

API 주소(`NEXT_PUBLIC_API_BASE_URL`)는 빌드할 때 브라우저 번들에 들어가고 기본값이
`http://localhost:<MOLDY_BACKEND_PORT>`입니다. CORS 허용 출처(`CORS_ALLOWED_ORIGINS`)도
`MOLDY_FRONTEND_PORT`를 따라갑니다. 그래서 `MOLDY_BACKEND_PORT`를 바꾸면 `--build`를 붙여
프론트엔드를 다시 빌드해야 합니다. 이 구성은 브라우저에서 `localhost`(또는 `127.0.0.1`)로
접속한다고 가정합니다. 다른 호스트 이름으로 접속하면 `NEXT_PUBLIC_API_BASE_URL`과
`CORS_ALLOWED_ORIGINS`를 함께 지정합니다.

로그인 화면에는 기본으로 3D 몰디가 나타납니다. 동작 줄이기를 켰거나 WebGL2를 쓸 수 없으면 기본 이미지를 표시합니다.
3D를 끄려면 루트 `.env`에 `NEXT_PUBLIC_MOLDY_LOGIN_3D=false`를 지정한 뒤
`docker compose up -d --build frontend`로 웹 UI를 다시 빌드합니다.

## 6. 설정 우선순위와 `backend/.env`

`backend/.env`는 없어도 됩니다. 있으면 무시하지 않고 읽습니다. 백엔드 컨테이너(`backend`, `migrate`,
`authz-bootstrap`)에서 같은 변수가 여러 곳에 있으면 위쪽이 이깁니다.

1. `docker-compose.yml`의 `environment:` 값. 셸 환경 변수나 루트 `.env`로 바꿀 수 있습니다.
   `DATABASE_URL`, `DATABASE_URL_SYNC`, `OPENFGA_API_URL`은 Compose 네트워크 주소로 고정되므로
   `backend/.env`의 `localhost` 값은 쓰이지 않습니다.
2. `backend/.env` (있을 때만).
3. `moldy_runtime` 볼륨에 생성된 값. 1·2에서 **비어 있거나 없는 변수만** 채웁니다:
   `ENCRYPTION_KEYS`, `JWT_SECRET`, `SKILL_SANDBOX_API_KEY`(`init-secrets`), `OPENFGA_STORE_ID`,
   `OPENFGA_MODEL_ID`(`authz-bootstrap`). `opensandbox`도 같은 방식으로 `SKILL_SANDBOX_API_KEY`를
   읽으므로 `backend/.env`에 값을 적으면 두 서비스에 같은 값이 들어갑니다.

`backend/.env`에 `ENCRYPTION_KEYS`나 `JWT_SECRET`을 적어 두었다면 그 값이 쓰입니다. 그 값을 나중에
바꾸거나 지우면 이미 저장한 자격 증명을 복호화하지 못하므로, 바꿀 때는 아래 초기화를 함께 합니다.

생성된 비밀 값은 볼륨 안에만 있고 저장소에는 들어가지 않습니다. 값을 직접 볼 필요는 없습니다.

앱은 동기·비동기 DB 연결에 모두 `moldy_app`을 씁니다. `init-secrets`가 만든 비밀번호는
`app_db_secret`에서 읽습니다. DB를 옮기거나 복원할 때는 `postgres_data`와 `app_db_secret`을
함께 복원합니다. `migrate`는 기존 앱 역할의 비밀번호를 자동으로 바꾸지 않습니다.
`migrate`는 `DB_RLS_ENABLED`가 `false`(기본값)이면 `moldy_app`에 `BYPASSRLS`를 주고, `true`이면
거둡니다. 기존 설치에서 RLS를 켤 때는 [운영 가이드](operator-setup.md#82-기존-설치-전환-순서)의 순서를
따르세요. RLS를 켠 설치에서 이 값이 빠지면 `migrate`가 멈추고 이유를 알려 줍니다. RLS를 끌 때는
`python -m app.migrations.org_authz_v1.rls_activation disable`을 먼저 실행한 뒤 값을 바꿉니다.

감사 기록은 매일 `audit_archive` 볼륨에 백업합니다. 별도 저장장치에 백업하려면 루트 `.env`의
`MOLDY_AUDIT_ARCHIVE_VOLUME`에 해당 디렉터리의 절대 경로를 지정합니다. 저장장치는 앱이 쓸 수 있고
승인받은 관리자만 읽을 수 있게 설정합니다. [감사 기록의 보관 기준](operator-setup.md#81-역할)을 참고하세요.

OpenFGA 접속 토큰(`OPENFGA_API_TOKEN`)과 OpenFGA DB 비밀번호(`OPENFGA_DB_PASSWORD`)는 개발용 기본값을
씁니다. 둘 다 Compose 내부 네트워크에서만 쓰이고 호스트 포트가 없습니다. 여러 사람이 쓰는 서버나 운영
설치에서는 루트 `.env`에 임의 값을 넣습니다. `OPENFGA_DB_PASSWORD`는 OpenFGA DB를 처음 만들 때만
적용되므로, 나중에 바꾸려면 초기화(`down -v`)가 필요합니다.

## 7. 로그와 상태

```bash
docker compose ps -a                      # 1회성 서비스 포함
docker compose logs -f backend            # 백엔드 로그
docker compose logs authz-bootstrap       # 고정된 store_id / model_id 확인
docker compose logs init-secrets          # generated / reusing
docker compose logs opensandbox           # 스킬 샌드박스 서버
docker compose logs pii-model-fetch       # downloaded / reusing / download failed
docker compose ps pii-detector            # 탐지 모델 서비스 상태
curl http://localhost:8001/api/health     # {"status":"ok"}
```

## 8. 중지와 초기화

```bash
docker compose down        # 중지. 데이터(볼륨)는 유지
docker compose down -v     # 중지 + 모든 볼륨 삭제: DB, 업로드·스킬 파일, OpenFGA, 생성된 비밀 값
```

데이터는 이름 있는 볼륨 `postgres_data`, `backend_data`, `openfga_data`, `moldy_runtime`,
`app_db_secret`(앱 DB 비밀번호), `audit_archive`(감사 기록 백업), `opensandbox_data`(샌드박스 서버 상태),
`pii_model`(가드레일 한국어 모델)에 남습니다.
`down -v` 후 다시 `up`하면 비밀 값이 새로 생성되고 첫 가입자가 다시 운영자가 됩니다.

## 9. 문제 해결

| 증상 | 확인할 것 |
|------|-----------|
| `port is already allocated` | 5절처럼 `MOLDY_*_PORT`로 포트를 바꿉니다. 5432는 로컬 PostgreSQL과 자주 겹칩니다 |
| `migrate` 또는 `authz-bootstrap`이 `Exited (1)` | `docker compose logs migrate` / `docker compose logs authz-bootstrap`. 고친 뒤 `docker compose up -d`를 다시 실행하면 1회성 서비스부터 다시 돕니다 |
| `authz-bootstrap`이 `Multiple matching stores` | 같은 OpenFGA에 `moldy` store가 여러 개입니다. `OPENFGA_STORE_ID`를 `backend/.env`에 지정하거나 `down -v`로 초기화합니다 |
| 브라우저에서 API 호출이 CORS 오류 | 접속한 주소와 `CORS_ALLOWED_ORIGINS`, `NEXT_PUBLIC_API_BASE_URL`이 맞는지 봅니다(5절) |
| 로그인 직후 다시 로그인 화면 | `backend/.env`에 `COOKIE_SECURE=true`가 있으면 http에서 쿠키가 저장되지 않습니다. 개발 구성은 `false`(기본값)로 둡니다 |
| 자격 증명 복호화 실패 | `ENCRYPTION_KEYS`가 바뀌었습니다(6절). 원래 값을 되돌리거나 `down -v`로 초기화합니다 |
| OpenFGA DB 인증 실패 | `OPENFGA_DB_PASSWORD`를 첫 기동 뒤에 바꿨습니다. 원래 값으로 되돌리거나 `down -v` |
| 빌드 중 `download.pytorch.org` `CERTIFICATE_VERIFY_FAILED` | TLS를 검사하는 망입니다. 루트 `.env`에 `MOLDY_BUILD_EXTRA_CA=<회사 CA 파일 경로>`를 넣고 다시 빌드합니다(2절 "가드레일 한국어 모델") |
| `pii-detector`가 unhealthy | `docker compose logs pii-model-fetch`와 `docker compose logs pii-detector`에서 다운로드 및 로드 상태를 봅니다. 다운로드할 수 없는 망이면 2절의 `docker compose cp`로 모델을 넣습니다. 한국어 모델을 필수로 지정한 채팅 보호는 모델이 복구될 때까지 해당 처리를 보류합니다 |
| 탐지 서비스는 healthy인데 채팅 보호가 적용되지 않음 | [텍스트 보호 설정](#웹-채팅과-프로젝트-룸의-텍스트-보호)에 따라 해당 경로의 설치 스위치, 회사 정책 게시 여부, 호환 워커 상태를 확인합니다 |
| 스킬 실행이 `Error: skill sandbox is unavailable.` | `docker compose ps opensandbox`가 healthy인지, `docker compose logs opensandbox`에 오류가 없는지 봅니다. Docker 소켓을 쓸 수 없는 환경이면 `SKILL_SANDBOX_ENABLED=false`로 끕니다 |

## 10. 다른 작업 방식과의 관계

- **uv/Bun 개발 환경** (CLAUDE.md "로컬 개발 환경 세팅"): 코드를 고치며 hot reload로 개발할 때 씁니다.
  `docker compose up -d postgres`로 DB만 띄우고 백엔드와 프론트엔드는 호스트에서 실행할 수 있습니다.
  이 경우 `backend/.env`의 `DATABASE_URL`이 `localhost:<MOLDY_POSTGRES_PORT>`를 가리켜야 합니다.
  Docker 전체 스택과 호스트 개발 서버를 동시에 띄우면 8001·3000 포트가 겹치므로 둘 중 하나의 포트를 바꿉니다.
- **기본 권한 모드**: `AUTHZ_MODE=legacy`로 뜹니다. OpenFGA와 bootstrap은 준비만 해 두고, shadow·enforce
  전환은 [조직·권한 운영 가이드](org-authz-operations.md) 2절을 따릅니다. 고정된 ID가 있으므로
  `AUTHZ_MODE=shadow docker compose up -d`로 바꾸면 아웃박스·대조 작업이 바로 등록됩니다.
- **내부 구간 TLS 오버레이**: 운영에 가까운 구성은 같은 서비스 위에
  [운영 환경 셋업 7절](operator-setup.md#7-내부-구간-tls와-인증서)의 오버레이를 겹칩니다. 오버레이는
  `migrate`, `authz-bootstrap`, `backend`의 DB·OpenFGA 접속을 모두 검증된 TLS로 바꾸고, 개발용 OpenFGA
  기본값을 받지 않으므로 루트 `.env`에 `OPENFGA_API_TOKEN`, `OPENFGA_DB_PASSWORD`, `MOLDY_TLS_KEY_GID`를
  넣어야 합니다.

  ```bash
  bash scripts/internal-tls-certs.sh
  docker compose -f docker-compose.yml -f docker-compose.tls.yml up -d --build
  ```

  `APP_ENV=production`으로 올릴 때는 [운영 환경 셋업](operator-setup.md) 1절의 필수 값
  (`COOKIE_SECURE=true`, `ALLOW_FIRST_USER_AS_ADMIN=false` 등)을 함께 설정해야 부팅 검증을 통과합니다.
