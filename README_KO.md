<div align="center">

<img src="docs/images/moldy-mascot.webp" alt="Moldy 마스코트" width="120">

# Moldy

**직접 설치해 쓰는 노코드 AI 에이전트 빌더. 에이전트를 말로 설명해 만들고, 대화하고, 일정에 맞춰 실행하고, 조직 안에서 공유합니다.**

[![Python](https://img.shields.io/badge/Python-3.12+-blue.svg)]()
[![Next.js](https://img.shields.io/badge/Next.js-16-black.svg)]()
[![React](https://img.shields.io/badge/React-19-61dafb.svg)]()
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)]()
[![LangGraph](https://img.shields.io/badge/LangGraph-1.x-purple.svg)]()
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-336791.svg)]()
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

한국어 · [English](README.md) · [기여 가이드](CONTRIBUTING.md) · [보안](SECURITY.md)

[몰디 화면](#moldy란) · [기능](#기능) · [빠른 시작](#빠른-시작) · [로컬 개발](#로컬-개발) · [설정](#설정) · [아키텍처](#아키텍처) · [테스트](#테스트) · [문서](#문서) · [메인테이너](#메인테이너)

<!-- project-current-source: migration=i100_agent_office_appearance; deepagents=0.7.43; ruff=0.16.5; refreshed=2026-12-06 -->

</div>

---

## Moldy란

Moldy는 코드 없이 AI 에이전트를 만드는 오픈소스 웹 애플리케이션입니다.
만든 에이전트와 채팅하고, 워크플로에서 작업을 연결하고, 일정에 맞춰 실행하거나
API로 호출할 수 있습니다.

### 에이전트와 대화하고 결과 확인하기

에이전트에게 일을 맡긴 뒤 채팅에서 답변과 도구 실행을 확인하고, 작업 중에 만든
파일을 대화 옆에서 열어볼 수 있습니다.

![리서치 브리프 요청과 답변이 있는 한국어 에이전트 채팅](docs/images/product/ko/chat.webp)

### 대화로 에이전트 만들기

맡기고 싶은 일을 설명하면 빌더가 모델, 지침, 도구와 스킬을 구성하도록 도와줍니다.

![리서치 브리프 에이전트를 만드는 한국어 대화형 빌더](docs/images/product/ko/builder.webp)

### 워크플로에서 작업 단계 연결하기

워크플로 편집기에서 받을 입력을 정하고, 에이전트가 처리할 단계와 최종 출력을
캔버스에서 연결합니다.

![입력과 자료 조사, 결과 출력이 연결된 한국어 워크플로 편집기](docs/images/product/ko/workflow.webp)

<details>
<summary>로그인과 에이전트 설정</summary>

**몰디에 로그인**

![한국어 몰디 로그인 화면](docs/images/product/ko/login.webp)

**에이전트 설정**

![모델과 지침을 설정하는 한국어 에이전트 설정 화면](docs/images/product/ko/settings.webp)

</details>

## 기능

### 채팅

- **스트리밍 실행.** 일반 채팅과 사이드 채팅은 assistant-ui와 AG-UI 1.0을 사용합니다.
  실행 중인 채팅을 다시 열면 저장된 메시지, 도구 결과, 미결 승인이 복원됩니다.
  실행 중에 입력한 메시지는 대기열에 넣을 수 있습니다.
- **목표와 백그라운드 작업.** 관련 설정을 켜면 완료 조건을 정해 목표를 맡기고,
  실행 중인 에이전트나 특정 서브에이전트에 보충 지시를 보낼 수 있습니다. 별도 작업은
  부모가 응답한 뒤에도 계속되며, 완료 알림에서 결과나 특정 파일 버전을 열 수 있습니다.
- **분기.** 사용자 메시지를 고치거나 답변을 다시 생성하면 LangGraph 체크포인트가
  갈라집니다. `<N/M>` 화살표로 형제 분기를 오갑니다.
- **사람 승인(HITL).** 위험한 도구 호출은 승인 카드에서 승인·거부하거나 인자를 고칠
  수 있고, 도구마다 허용된 결정만 보입니다. 대기 중인 호출 여러 건을 한 번에 승인할
  수도 있습니다. 에이전트가 사용자에게 질문(`ask_user`)할 수도 있습니다.
- **생성형 UI.** 도구 결과를 JSON 대신 표, 차트, 수치 카드, 터미널 출력으로 보여 줍니다.
- **첨부.** 올린 파일은 메시지와 대화 파일 목록에 나옵니다. 텍스트 파일은 모델에
  맥락으로 전달됩니다. 조직에서 별도 비전 모델을 설정하면 텍스트 전용 채팅에서도
  첨부 이미지의 설명을 사용할 수 있습니다.
- **찾기, 내보내기, 다시 시도.** Ctrl/Cmd+F로 대화 안을 찾고, 대화를 Markdown이나
  JSON으로 내보내며, 실패한 실행은 오류와 함께 다시 시도 버튼을 보여 줍니다.
- **긴 대화.** 맥락 압축(compaction) 뒤에는 요약 표시가 남고, 입력창에 컨텍스트 창
  사용량 게이지가 있습니다. 고정한 대화 요약과 오른쪽 레일의 개요로 위치를 찾습니다.
- **서브에이전트.** 위임받은 서브에이전트가 이름이 붙은 카드와 팀 스트립으로 보입니다.
- **사이드 채팅.** 답변의 텍스트를 선택해 그 부분을 인용한 별도 대화를 엽니다.
- **공유 링크와 추적.** 읽기 전용 `/shared/<id>` 페이지, 대화별 추적(trace) 화면,
  메시지별 토큰 사용량(TTFT, 초당 토큰 포함), 선택적 LangSmith·Langfuse 전송.
- **MCP Apps.** MCP 서버가 제공하는 UI 리소스를 채팅 안에 그립니다.

### 에이전트 만들기

- **세 가지 생성 방법:** 대화형 빌더(요구 사항을 묻고 선택지를 제안하는 메타 에이전트),
  직접 입력 양식, 템플릿.
- **런타임 정책.** 에이전트의 런타임 정책은 버전으로 관리되고, 대화마다 시작 시점의
  정책 스냅숏을 바꾸지 않고 유지합니다([ADR-022](docs/design-docs/adr-022-runtime-policy-lifecycle.md)).
- **모델.** 자격 증명으로 모델 목록 가져오기, 모델 테스트와 상태 확인, 에이전트별
  대체 모델 목록. 운영자는 빌더·어시스턴트·이미지 생성에 쓸 시스템 모델
  (`text_primary`, `text_fallback`, `image`)을 고릅니다.
- **어시스턴트 패널.** 에이전트 설정 편집을 돕는 앱 내 어시스턴트.

### 도구, 스킬, MCP

- **내장 도구:** 웹 검색, 웹 스크래퍼, 현재 날짜·시각, Tavily, 네이버·Google 검색,
  Gmail, Google Calendar, Google Chat 웹훅, HTTP 요청.
- **MCP 서버:** stdio, SSE, Streamable HTTP 전송. 레지스트리 프리셋, 저장 전 도구 확인,
  MCP OAuth를 지원합니다.
- **스킬.** 스킬은 `SKILL.md`와 부속 파일입니다. 편집기에서 직접 쓰거나 `.skill`
  패키지로 올리거나, 스킬 빌더(`/skills/builder`)와 대화하며 만듭니다. 스킬마다 소스,
  버전과 되돌리기, 평가(스킬 있음/없음 비교와 비용 포함), 사용자 피드백을 다루는
  스튜디오가 있습니다. 스킬 스크립트는 `execute_in_skill`로 실행되며 기본적으로 승인을
  거치고, `SKILL_SANDBOX_ENABLED`(Docker 스택에서는 켜짐)이면 호출마다 새 샌드박스
  컨테이너에서 실행됩니다.

### 마켓플레이스, 아티팩트, 기억, API, 일정

- **마켓플레이스.** 스킬, MCP 서버 템플릿, 에이전트 명세를 게시하고 독립된 사본으로
  설치합니다. 설치할 때 자격 증명을 연결하고, 게시물은 운영자가 검토합니다.
- **아티팩트.** 에이전트가 쓴 파일은 `/artifacts`에 모이고 채팅 오른쪽 레일에서
  미리 봅니다.
- **기억.** 사용자·에이전트 기억과 설정, 승인이 필요한 기억 제안, 채팅의 회상 칩.
  에이전트에는 공유 메모도 있습니다.
- **Agent API.** 에이전트를 API 키 뒤에 배포해 다른 시스템에서 호출합니다
  ([docs/agent-api.md](docs/agent-api.md)).
- **일정.** cron·간격 트리거, 실행 횟수 한도, 종료 시각, 연속 실패 시 자동 일시 중지,
  실행 이력.

### 조직과 권한

조직·권한 계층([ADR-023](docs/design-docs/adr-023-org-authz.md))은 머지되어 있지만
엄격한 동작은 기본으로 꺼져 있습니다(`AUTHZ_MODE=legacy`, `DB_RLS_ENABLED=false`).
기존 설치는 업그레이드할 때 기본 회사와 기본 조직으로 옮겨집니다.

- **회사와 조직.** 회사(tenant) 아래에 조직, 구성원, 그룹, 역할이 있습니다. 조직은
  사이드바에서 바꿉니다. `DEPLOYMENT_MODE`로 단일 회사(`single_tenant`)와
  SaaS(`multi_tenant`)를 고릅니다.
- **초대와 가입 정책.** 조직·회사 초대(`/invite/<token>`). `REGISTRATION_POLICY`는
  `default_org`, `personal_tenant`, `invite_only`, `closed` 중 하나입니다.
  `personal_tenant`(`multi_tenant` 전용)는 초대 없이 가입한 사람마다 그 사람이 관리하는
  개인 회사와 조직을 만들어, 모르는 사용자끼리 회사 경계로 분리합니다.
- **공유.** 에이전트, 스킬, 도구, MCP 서버, 자격 증명을 사용자·그룹·조직과 공유합니다.
  자원마다 접근 목록과 소유권 이전이 있습니다.
- **OpenFGA.** 권한 모델은 [`backend/app/authz/model.fga`](backend/app/authz/model.fga)에
  있습니다. `legacy` → `shadow`(OpenFGA 판정은 기록·비교만) → `enforce` 순으로 옮기고,
  `AUTHZ_ENFORCE_TYPES`로 자원 유형을 하나씩 강제합니다. 동기화 상태는
  `/settings/admin/authz`에서 봅니다.
- **실행 준비와 연결.** 실행 전에 에이전트의 자격 증명과 연결을 쓸 수 있는지 확인하고
  빠진 것을 보여 줍니다. 자격 증명은 공유 또는 사용자별로 둘 수 있고, 도구에 본인
  로그인이 필요하면 채팅에 연결용 `auth_required` 카드가 나옵니다.
- **접근 요청과 알림.** 사용자는 자원 접근을 요청하고, 관리자는
  `/settings/organization/requests`에서 검토합니다. 사이드바에 알림 종이 있습니다.
- **감사와 사용 한도.** 감사 기록, 사용량 보고, 회사·조직·사용자·에이전트별 비용
  한도(80%에서 경고, 100%에서 차단).
- **회사 SSO.** OIDC와 LDAP/Active Directory, DNS 도메인 확인, 첫 로그인 시 계정 생성,
  그룹→역할 매핑.
- **데이터 격리.** 선택적 회사 단위 PostgreSQL RLS, 회사별 데이터 키, 회사 내보내기·
  삭제 예약·영구 삭제, 그리고 허용하지 않은 평문 내부 연결이면 운영 모드 기동을 거부하는
  점검.
- **관리 화면.** 회사(`/settings/company`: 구성원, 모델, 정책, SSO), 조직
  (`/settings/organization`: 구성원, 그룹, 역할, 카탈로그, 요청), 플랫폼
  (`/settings/admin/tenants`, `multi_tenant`에서만).

### 자격 증명

- **Cipher V2.** 자격 증명은 HKDF-SHA256 + AES-256-GCM으로 암호화하며, 여러 키를 두고
  정기적으로 활성 키로 다시 암호화합니다.
- **시스템·사용자 자격 증명.** 시스템 자격 증명은 운영자가, 개인 자격 증명은 사용자가
  `/credentials`에서 관리합니다. 외부 비밀은 Vault나 환경 변수 참조로 둘 수 있습니다.
- **회사 공유 키.** 회사 관리자가 등록해 조직에 지정한 키는 그 조직 구성원의 에이전트 채팅
  (본인 키가 없을 때, 또는 모델 기본 키로 지정됐을 때)과 공유 계정 모드의 도구·MCP 서버에
  쓰입니다. 플랫폼(운영자) 키는 에이전트 채팅에 쓰지 않습니다(ADR-016 §9).
- **국내 서비스.** SRT, KTX, 숲나들e, KIPRIS, DART, ODsay, 쿠팡 파트너스, K-Skill 프록시
  정의가 있습니다.

### 몰디 오피스

몰디 오피스는 프로젝트 룸에 추가로 제공되는 3D 보기입니다. 룸을 3D로 열면 에이전트들이 어디서 무슨 일을 하는지 볼 수 있습니다. 업무를 맡기면 전서구가 담당 몰디의 책상으로 봉투를 배달합니다. 결재가 필요한 몰디는 그 자리에서 손을 들고, 사용자는 바로 승인할 수 있습니다. 화이트보드에서는 동료와 주고받은 대화를, 서가에서는 작업으로 남긴 파일의 해당 버전을 열 수 있습니다.

![여섯 몰디가 책상에 앉아 있는 Research Lab 룸의 한국어 3D 화면](docs/images/product/ko/office.webp)

기존 룸의 에이전트는 입장과 동시에 몰디로 나타납니다. 몰디를 누르면 사원 카드에서 업무를 확인하거나 외형을 꾸밀 수 있습니다. 쉬는 동안에는 탁구를 치거나 커피를 마시고, 메뉴에서 크리스마스·할로윈 스킨을 고르면 사무실 분위기도 달라집니다.

[몰디 오피스 시작하기](#몰디-오피스-시작하기)

## 빠른 시작

Docker와 Compose가 필요합니다. 새로 clone한 저장소에서:

```bash
git clone https://github.com/YooSuhwa/natural-mold.git
cd natural-mold
docker compose up -d --build
```

이 명령 하나로 PostgreSQL, OpenFGA와 1회성 bootstrap, DB 마이그레이션, 스킬 실행 샌드박스
서버, 백엔드, 프론트엔드가 빌드되고 실행됩니다. 권한 판정은 여전히 `legacy` 모드로 시작합니다.
스킬 스크립트는 호출마다 새 샌드박스 컨테이너에서 실행되고, 샌드박스 서버는 Docker 소켓으로 그
컨테이너를 만듭니다([docs/design-docs/skill-sandbox-docker.md](docs/design-docs/skill-sandbox-docker.md)).
그다음:

1. http://localhost:3000/register 에서 계정을 만듭니다. Docker 스택에는 시드 계정이 없고,
   `ALLOW_FIRST_USER_AS_ADMIN=true`(기본값)이면 처음 만든 계정이 운영자(`super_user`)가
   됩니다. 운영자 계정을 만든 뒤에는 끕니다.
2. `/settings/system-credentials`에서 LLM 키를 등록합니다(OpenAI, Anthropic, Google,
   OpenRouter, OpenAI 호환 엔드포인트).
3. `/settings/system-llm`에서 시스템 모델을 고릅니다. 설정 전에는 빌더, 어시스턴트,
   이미지 생성이 명시적인 오류를 냅니다.
4. `/settings/models`에서 에이전트가 쓸 모델에 자격 증명을 연결하고 `/agents`에서
   에이전트를 만듭니다.

구성 요소, 호스트 포트 변경(예: `MOLDY_POSTGRES_PORT`), 처음부터 다시 시작하는 방법
(`docker compose down -v`는 볼륨을 지웁니다)은
[docs/docker-quickstart.md](docs/docker-quickstart.md)에 있습니다. 운영 설정(비밀 값,
보안 쿠키, TLS)은 [docs/operator-setup.md](docs/operator-setup.md)와
[docs/org-authz-operations.md](docs/org-authz-operations.md)를 봅니다.

### 몰디 오피스 시작하기

저장소 루트에서 오피스 게이트웨이를 함께 실행합니다.

```bash
docker compose -f docker-compose.yml -f docker-compose.office.yml up -d --build
```

1. [몰디 게이트웨이](http://localhost:8080)에서 로그인합니다. 처음 설치했다면 [회원가입](http://localhost:8080/register) 후 [빠른 시작](#빠른-시작)에 따라 모델을 설정합니다.
2. [Projects](http://localhost:8080/projects)에서 볼 수 있는 룸을 엽니다. 처음이라면 **룸 만들기**를 누르고 에이전트를 추가합니다.
3. 룸 상단에서 **3D로 보기**를 누릅니다. [오피스 홈](http://localhost:8080/office/)으로 바로 들어가도 됩니다. 볼 수 있는 활성 룸이 하나면 그 룸이 열리고, 여러 개면 목록에서 고릅니다.

사무실을 먼저 둘러보려면 [몰디 여섯 명이 있는 시연 룸](http://localhost:8080/office/studio)을 여세요. 회사 워크스페이스에서는 관리자가 회사·조직의 기능 설정에서 **프로젝트 룸**과 **몰디 오피스**를 켤 수 있습니다.

시연 룸만 로컬에서 띄우려면 Node.js 22와 pnpm을 준비한 뒤 저장소 루트에서 실행합니다.

```bash
pnpm install --frozen-lockfile
pnpm --dir office dev
```

Vite가 출력한 로컬 주소에서 `/office/studio`를 여세요. 개발 서버를 기존 몰디 웹과 API에 연결하는 방법은 [오피스 가이드](office/README.md)에 있습니다.

### 스킬 샌드박스

Docker 스택에서는 `execute_in_skill`을 호출할 때마다 새 컨테이너에서 실행하고, 호출이 끝나면
그 컨테이너를 지웁니다. 스크립트는 일반 사용자로 실행되고, 그 스킬의 파일과 대화의 출력 파일만
보며, 자격 증명은 그 명령에만 들어갑니다. 네트워크는 스킬이 `requires_network`를 선언했을 때만
열리고, 그때도 내부 주소는 막힙니다.

```bash
docker compose ps opensandbox                       # 샌드박스 서버: healthy
docker compose logs opensandbox                     # 서버 로그
docker ps --filter name=sandbox-                    # 스킬이 실행되는 동안에만 보이는 샌드박스
SKILL_SANDBOX_ENABLED=false docker compose up -d    # 끄기: 백엔드 컨테이너 안에서 실행
```

처음 기동할 때 OpenSandbox 이미지(약 730 MB)를 받습니다. `opensandbox` 서비스는 Docker
소켓으로 컨테이너를 만들기 때문에 Docker 호스트를 제어할 수 있습니다. 로컬 개발
(`uv run uvicorn`)에서는 기본으로 꺼져 있습니다. 로컬에서 쓰는 방법은
[docs/design-docs/skill-sandbox-docker.md](docs/design-docs/skill-sandbox-docker.md) 5절에 있습니다.

### 가드레일 한국어 모델

스택은 가드레일이 쓸 한국어 개인정보 모델 서비스 `pii-detector`도 띄웁니다(아직 채팅에 적용되는
가드레일 미들웨어는 없습니다). `pii-model-fetch`가 처음 기동할 때 Hugging Face에서 고정 리비전의
schift-ko-pii-v7 파일(약 160 MB)을 받고 해시를 확인합니다. 모델이 없거나 서비스가 멈추면 백엔드는
ko-pii 규칙으로 대신 검사합니다.

```bash
docker compose logs pii-model-fetch          # downloaded / reusing / download failed
docker compose ps pii-detector               # 모델을 읽으면 healthy
GUARDRAIL_PII_MODEL_URL= docker compose up -d   # 모델 없이 규칙만
```

운영자는 **설정 → 가드레일 모델**(`/settings/guardrail-model`)에서 모델을 켜고 끄고, 주소를
바꾸고, 연결 테스트를 할 수 있습니다. 저장한 값은 되돌리기 전까지 환경변수보다 우선합니다.

TLS를 검사하는 사내망에서는 이미지 빌드가 PyTorch CPU 인덱스에 닿도록 루트 `.env`에
`MOLDY_BUILD_EXTRA_CA=<회사 CA 파일 경로>`를 넣습니다. 받아 둔 모델을 직접 넣는 방법은
[docs/docker-quickstart.md](docs/docker-quickstart.md)에 있습니다.

## 로컬 개발

필요한 것: [uv](https://docs.astral.sh/uv/)(Python 3.12 자동 설치), Node.js 22
(`.node-version`)와 [pnpm](https://pnpm.io/), PostgreSQL용 Docker.

```bash
# DB
docker compose up -d postgres

# 백엔드 (http://localhost:8001/docs)
cd backend
cp .env.example .env            # ENCRYPTION_KEYS, JWT_SECRET 설정
uv sync
uv run alembic upgrade head     # head: i100_agent_office_appearance
uv run uvicorn app.main:app --reload --reload-dir app --port 8001

# 런 워커, 새 터미널에서 저장소 루트 기준
cd backend
uv run python -m app.jobs.worker --types conversation.run,conversation.run@v2,conversation.run@v3,conversation.room.run@v1,conversation.room.run@v2,conversation.room.run@v3,conversation.room.run@v4,conversation.room.run@v5,conversation.room.run@v6,trigger.run,agent_api.run

# 프론트엔드 (http://localhost:3000), 다른 터미널에서
cd frontend
cp .env.example .env.local      # NEXT_PUBLIC_API_BASE_URL=http://localhost:8001
pnpm install
pnpm dev
```

`backend/.env.example`은 `E2E_SEED_USER_ENABLED`를 켜 두어 기동할 때 로컬 Playwright용
`super_user`를 만듭니다(`APP_ENV=production`에서는 건너뜀). 이 계정이 먼저 생기므로
직접 가입한 계정은 첫 사용자가 아닙니다. E2E 계정으로 로그인하거나 처음 기동하기 전에
시드를 끕니다.

**worktree.** git worktree에서는 `bash scripts/worktree-setup.sh`를 한 번 실행합니다.
`backend/.env`를 main checkout으로 연결해 모든 worktree가 같은 DB, `ENCRYPTION_KEYS`,
`JWT_SECRET`을 씁니다. 백엔드를 여러 개 띄울 때는 프론트 포트, 백엔드 포트,
`CORS_ALLOWED_ORIGINS`, `NEXT_PUBLIC_API_BASE_URL`을 한 쌍으로 맞추고
`pnpm dev -- --port <port>`로 포트를 고정합니다. 한 DB에 백엔드가 여럿 붙으면 예약
작업이 두 번 돌 수 있습니다.

### 채팅 통신과 원복

브라우저 채팅에는 AG-UI를 사용합니다. 기존 설치를 갱신할 때는 백엔드
마이그레이션을 `i100_agent_office_appearance`까지 적용합니다. 배포를
원복하기 전에 현재 스키마를 적용한 복제 DB에서 직전 호환 서버와 프런트엔드
이미지 조합을 검증합니다.

## 설정

전체 목록은 [`backend/.env.example`](backend/.env.example)에 있습니다. 주요 설정:

| 변수 | 기본값 | 설명 |
|---|---|---|
| `DATABASE_URL`, `DATABASE_URL_SYNC` | 로컬 `moldy` DB | 앱용 async URL과 LangGraph 체크포인터용 sync URL. DB를 바꾸면 둘 다 바꿉니다. |
| `ENCRYPTION_KEYS` | 없음 | 콤마로 구분한 64자 hex 키, 첫 번째가 활성 키. `python -c "import secrets; print(secrets.token_hex(32))"` |
| `JWT_SECRET` | 없음 | 액세스 토큰 서명 키. |
| `APP_ENV` | `dev` | `production`이면 기동 안전 점검을 하고 개발용 시드를 건너뜁니다. |
| `ALLOW_FIRST_USER_AS_ADMIN` | `true` | 처음 가입한 사용자가 `super_user`가 됩니다. |
| `REGISTRATION_POLICY` | `default_org` | `default_org`, `personal_tenant`(`multi_tenant` 전용), `invite_only`, `closed`. |
| `DEPLOYMENT_MODE` | `single_tenant` | `multi_tenant`이면 플랫폼 회사 관리가 열립니다. |
| `AUTHZ_MODE` | `legacy` | `legacy`, `shadow`, `enforce`. |
| `AUTHZ_ENFORCE_TYPES` | 빈 값 | `enforce`에서 강제할 유형. 빈 값은 전체 유형입니다. |
| `OPENFGA_API_URL`, `OPENFGA_API_TOKEN`, `OPENFGA_STORE_ID`, `OPENFGA_MODEL_ID` | `http://openfga:8080`, 빈 값 | `shadow`부터 필요. store·model ID는 `python -m app.authz.cli bootstrap` 결과로 정합니다. |
| `DB_RLS_ENABLED` | `false` | 회사 단위 RLS. 운영 가이드의 DB 역할 분리 뒤에만 켭니다. |
| `CORS_ALLOWED_ORIGINS` | `http://localhost:3000,...` | 모든 프론트엔드 origin을 넣습니다. |
| `NEXT_PUBLIC_API_BASE_URL` | `http://localhost:8001` | 프론트엔드. 빌드할 때 번들에 들어갑니다. |
| `CHAT_RUN_RECOVERY_ENABLED` | `true` | 등록된 채팅의 소유 API가 heartbeat를 보내지 않으면 다른 API가 같은 런을 이어받습니다. `false`로 두면 새 채팅 등록을 멈추고, 소유자를 잃은 기존 런은 일반 스위프에서 종료합니다. |
| `CHAT_RUN_EXECUTION` | `worker` | 채팅·트리거·Agent API 실행을 해당 유형의 워커가 맡습니다. 워커가 없거나 `api`로 설정하면 API 프로세스에서 실행합니다. |
| `CONVERSATION_GOALS_ENABLED` | `true` | 완료 조건이 있는 목표의 운영자 비상 정지. 사용 여부는 기능 설정 `chat.goals`(회사, 조직 순)로 정합니다. 목표가 혼자 갈 수 있는 범위도 같은 화면에서 정합니다: `chat.goals.max_followups`(기본 3), `chat.goals.max_no_progress`(기본 3), `chat.goals.max_cost_usd`(후속 실행 추정 비용, 기본 20). 조직은 회사 상한 안에서 고릅니다. 에이전트 편집자는 그 에이전트 대화에서 목표를 끌 수 있습니다(실행 정책 `goals.enabled`). |
| `CONVERSATION_GOAL_ORG_IDS` | `[]` | `chat.goals` 설정이 생기기 전에 등록한 조직. 회사나 조직이 설정을 저장하기 전까지 목표를 계속 사용하며, 새 등록은 설정으로 합니다. |
| `CHAT_STEER_ENABLED` | `true` | 실행 중 보충 지시의 비상 정지입니다. 사용 여부는 회사 설정과 조직 설정의 기능 항목에서 정합니다(개인 테넌트 기본 켬, 회사 테넌트 기본 끔). |
| `INDEPENDENT_CHAT_JOBS_ENABLED` | `true` | 독립 작업(에이전트 시작, 사용자 시작)의 설치 전체 긴급 정지 스위치입니다. 서버는 기능을 제공하고, 회사와 조직이 설정 → 기능 화면(`agents.async_subagents`)에서 켭니다. `.env` 편집이나 재시작이 필요 없습니다. |
| `CHILD_TASKS_ENABLED` | `false` | 실행 중인 하위 에이전트 하나에 지시를 보내는 기능(F04)의 설치 전체 긴급 정지 스위치입니다. 켜면 회사와 조직이 설정 → 기능 화면(`agents.async_subagents` 아래 `agents.async_subagents.child_instructions`)에서 정합니다. 끄면 새 지시 경로가 모두 닫히고, 이미 실행에 묶인 하위 작업은 그대로 끝납니다. |
| `CHAT_WORK_NOTIFICATIONS_ENABLED` | `true` | 사용자 알림함으로 가는 작업 종료 알림(`chat.work_notifications`)의 설치 전체 긴급 정지 스위치입니다. 다른 것은 멈추지 않습니다. 알림을 꺼도 자식 작업을 맡길 수 있고 결과는 맡긴 대화로 옵니다. 정지 전에 쌓인 알림은 발송됩니다. 사용자는 설정 → 화면에서 받을 알림을 고릅니다(`chat.work_notifications.delivery`: 모두, 내가 할 일이 있을 때만, 받지 않기). |
| `CHAT_STEER_ATTACHMENTS_ENABLED` | `false` | 실행 중인 런에 바로 반영하는 지시("지금 반영")에 첨부와 자료 참조를 함께 보낼 수 있게 합니다. 런의 입력과 같은 방식으로 처리합니다. 모든 API와 워커가 이를 읽는 버전이 된 뒤 켭니다(`docs/operator-setup.md` 10절). `false`는 비상 정지로, 새 지시는 거절하고 이미 받은 지시는 첨부와 함께 다음 런으로 넘깁니다. |
| `INBOX_AGENT_SOURCES_ENABLED` | `true` | 에이전트가 대화에 입력을 넣을 수 있게 합니다(백그라운드 서브에이전트 결과, 부모의 후속 지시, 다른 대화의 요청과 회신). 구버전 서버가 남아 있는 롤링 업그레이드 동안에는 `false`로 두었다가 모든 서버가 이 행을 읽는 버전이 되면 지웁니다(`docs/operator-setup.md` 9.2). 긴급 정지로도 씁니다. 다른 대화의 요청은 사용자가 수신을 켠 뒤 받습니다. |
| `INBOX_AUTO_RUN_LIMIT`, `INBOX_AUTO_RUN_COST_LIMIT` | `5`, `0` | 사용자가 입력하지 않았는데 한 대화가 연달아 시작할 수 있는 런 수와 그 비용 합계 상한입니다(`0`은 상한 없음). 조직은 횟수를 더 낮출 수 있습니다. |
| `OPENAI_PROMPT_CACHE_ORG_IDS` | `[]` | 공식 OpenAI API 캐시 키를 사용할 조직의 초기 목록. 회사 설정 → 모델에서 이 회사에 해당하는 조직을 확인하고 저장하면 다음 런부터 회사 목록을 쓴다. 빈 목록도 회사 설정으로 적용한다. 같은 선택을 다시 저장해도 변경 이력이 늘지 않는다. ‘설치 설정 따르기’로 되돌릴 수 있다. |
| `SKILL_SANDBOX_ENABLED` | `false` (Docker 스택은 `true`) | 스킬 스크립트를 호출마다 새 OpenSandbox 샌드박스에서 실행. 서버가 없으면 호스트로 대신 실행하지 않고 실패합니다. |
| `SKILL_SANDBOX_DOMAIN`, `SKILL_SANDBOX_API_KEY` | `127.0.0.1:18080`, 빈 값 | 샌드박스 서버 주소와 키. Docker 스택이 둘 다 설정합니다(`opensandbox:8090`, 생성된 키). |
| `SKILL_SANDBOX_USE_SERVER_PROXY` | `false` (Docker 스택은 `true`) | 서버를 거쳐 샌드박스에 접속. 백엔드가 컨테이너 안에 있을 때 필요합니다. |
| `SKILL_SANDBOX_IMAGE` | `python:3.12-slim` (Docker 스택은 `moldy-skill-sandbox:local`) | 샌드박스 이미지. `moldy-skill-sandbox`에는 Node 22와 skill-node 패키지도 있습니다. |
| `SKILL_SANDBOX_CPU`, `SKILL_SANDBOX_MEMORY` | `1`, `512Mi` | 샌드박스 하나의 한도. |
| `GUARDRAIL_PII_MODEL_URL` | 빈 값 (Docker 스택은 `http://pii-detector:8095`) | 가드레일 한국어 모델 서비스. 설정 → 가드레일 모델의 기본값입니다. 비어 있거나 서비스가 실패하면 ko-pii 규칙으로 대신 검사합니다. |
| `GUARDRAIL_PII_MODEL_API_KEY`, `GUARDRAIL_PII_MODEL_TIMEOUT_SECONDS` | 빈 값, `15` | 서비스가 `PII_DETECTOR_API_KEY`를 설정했을 때만 쓰는 키, 요청 시간 제한. |
| `GUARDRAIL_DEFAULT_TEMPLATE` | 빈 값 | 회사 정책이 생기기 전까지 모든 일반 에이전트 실행에 적용할 기본 가드레일 템플릿. `kr-default`(비밀값 차단, 한국 식별번호 치환, 연락처 마스킹, 이름·주소는 모델에 가명으로 보내고 답변에서 복원), `kr-natural`(같은 규칙에 표지 대신 지어낸 한국 이름) 또는 `kr-observe`(기록만). 빈 값이면 끔, 모르는 이름이면 실행이 실패합니다. |
| `MOLDY_BUILD_EXTRA_CA` | 빈 값 | 루트 `.env`, Docker 전용. TLS를 검사하는 망에서 `pii-detector` 이미지 빌드가 신뢰할 CA 묶음. 이미지에 남지 않습니다. |

LLM 키는 화면에서 등록하는 것을 권장합니다. 개발 환경에서는 `OPENAI_API_KEY`,
`ANTHROPIC_API_KEY` 같은 변수를 기동 시 시스템 자격 증명으로 옮기고, 운영 환경은
이 과정을 건너뜁니다. 도구 키(Tavily, 네이버, Google)는
[docs/tool-setup-guide.md](docs/tool-setup-guide.md)에 있습니다.

## 아키텍처

| 구성 | 기술 |
|---|---|
| 프론트엔드 | Next.js 16 (App Router), React 19, TailwindCSS v4, shadcn/ui, assistant-ui, TanStack Query, Jotai, next-intl |
| 백엔드 | FastAPI, SQLAlchemy 2.0 async, Alembic, APScheduler, Python 3.12 |
| 에이전트 런타임 | LangChain 1.x, LangGraph 1.2.24, `deepagents` 0.7.43 (`create_deep_agent`), LangGraph `AsyncPostgresSaver` |
| 데이터 | PostgreSQL 16, Alembic head `i100_agent_office_appearance` |
| 권한 | 소유자 판정(legacy) 또는 OpenFGA(shadow / enforce), 선택적 PostgreSQL 행 단위 보안(RLS) |
| 라이선스 | MIT |

```mermaid
flowchart LR
  UI["Frontend<br/>Next.js 16 + assistant-ui"] -- "REST + SSE" --> API["Backend<br/>FastAPI routers → services"]
  API --> RT["agent_runtime<br/>deepagents create_deep_agent"]
  API --> AZ["authz<br/>legacy / shadow / enforce"]
  AZ --> FGA[("OpenFGA")]
  API --> PG[("PostgreSQL 16<br/>app data + checkpoints")]
  RT --> PG
  RT --> EXT["LLM providers · MCP servers · tools"]
  SCH["APScheduler<br/>triggers, sync, retention"] --> API
```

- 백엔드 계층: `routers/`(HTTP와 권한 정책) → `services/`(업무 로직) →
  `models/`(SQLAlchemy).
- `agent_runtime/`은 모델, 도구, 스킬, 기억, 서브에이전트, 미들웨어를 조립해
  `create_deep_agent`로 실행합니다. 채팅 서비스는 저장된 LangGraph 실행 이벤트를
  AG-UI로 변환해 SSE로 전송합니다.
- 권한 원본은 PostgreSQL에 있고, OpenFGA는 아웃박스로 동기화되는 파생 사본입니다.
- 프론트엔드: `lib/api/` → TanStack Query 훅 → 컴포넌트, 클라이언트 상태는 Jotai.

자세한 내용은 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)에 있습니다.

## 테스트

| 묶음 | 명령 | 걸리는 시간 |
|---|---|---|
| 백엔드 단위(SQLite 메모리) | `cd backend && uv run pytest -n 4` (빠른 장비는 `-n 8`까지) | 약 5~7분 |
| 백엔드 린트 | `cd backend && uv run ruff check .` (Ruff 0.16.5) | 수 초 |
| 프론트엔드 단위(vitest) | `cd frontend && pnpm test -- --run` | 약 2.5분 |
| 프론트엔드 점검 | `pnpm lint`, `pnpm exec tsc --noEmit`, `pnpm build` | 수 분 |
| 네이티브 PostgreSQL 레인(Docker 필요) | `bash scripts/run-isolated-postgres-tests.sh all --manifest <file>.json` | 템플릿 DB 캐시(PR #315)가 있으면 약 6분, 없으면 더 걸림 |
| E2E(Playwright) | `cd frontend && pnpm test:e2e` | 프로젝트에 따라 다름 |

- PostgreSQL 레인은 일회용 PostgreSQL 16 컨테이너를 띄워 마이그레이션하고 통합
  테스트를 돌린 뒤, 만든 것을 기록해 정리할 수 있게 합니다. 정리 확인:
  `cd backend && uv run python ../scripts/check-isolation-cleanup.py ../<file>.json`.
- `tests/integration/`은 기본 pytest 실행에서 빠집니다. `-m integration`으로 실행합니다.
- E2E는 기본으로 scripted 모델을 써서 LLM 키가 필요 없습니다. 포트 격리와 시드 계정은
  [CLAUDE.md](CLAUDE.md)에 있습니다.
- CI는 백엔드, PostgreSQL, 타입 검사, 프론트엔드, OpenFGA 모델, E2E smoke 작업을 병렬로
  돌리며 전체 약 20분 걸립니다.
- `git push`는 `.husky/pre-push` 훅에서 변경과 관련된 백엔드·프론트엔드 테스트를 실행합니다. 전체 테스트는 PR에서 실행합니다.

## 문서

| 문서 | 내용 |
|---|---|
| [docs/docker-quickstart.md](docs/docker-quickstart.md) | Docker Compose로 전체 스택 실행 |
| [docs/operator-setup.md](docs/operator-setup.md) | 운영 설정, 첫 운영자, TLS, RLS |
| [docs/org-authz-operations.md](docs/org-authz-operations.md) | 조직·OpenFGA 권한 단계적 적용 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 시스템 아키텍처 |
| [docs/PRD.md](docs/PRD.md), [docs/PRD-screens.md](docs/PRD-screens.md) | 제품 요구 사항과 화면 |
| [docs/design-docs/index.md](docs/design-docs/index.md) | 아키텍처 결정 기록(ADR-001~ADR-024) |
| [docs/exec-plans/index.md](docs/exec-plans/index.md) | 실행 계획 |
| [docs/marketplace-resources-prd.md](docs/marketplace-resources-prd.md) | 마켓플레이스 |
| [docs/agent-api.md](docs/agent-api.md) | Agent API |
| [docs/tool-setup-guide.md](docs/tool-setup-guide.md) | 내장 도구 키 설정 |
| [docs/e2e-coverage.md](docs/e2e-coverage.md) | E2E 범위 |
| [CLAUDE.md](CLAUDE.md), [frontend/AGENTS.md](frontend/AGENTS.md) | 개발 규칙 |

## 메인테이너

| 메인테이너 | 역할 |
|---|---|
| [@YooSuhwa](https://github.com/YooSuhwa) | 프로젝트 소유자 |
| [@ranian963](https://github.com/ranian963) | 리드 메인테이너: 에이전트 런타임, 권한, 백엔드와 프런트엔드 |

새 PR의 리뷰 요청은 [`.github/CODEOWNERS`](.github/CODEOWNERS)를 따릅니다.

## 기여와 라이선스

[CONTRIBUTING.md](CONTRIBUTING.md)를 봅니다. 보안 문제는 [SECURITY.md](SECURITY.md)의
절차로 알려 주세요.

[MIT](LICENSE). Copyright (c) 2026 Moldy contributors.
