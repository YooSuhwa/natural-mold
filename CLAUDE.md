# Moldy — AI Agent Builder

노코드로 AI 에이전트를 만들고, 채팅하고, 스케줄링하는 웹 애플리케이션.
**ADR-016에 따라 멀티유저 인증 적용 완료** (JWT + super_user). 운영자(super_user)와 일반 사용자 권한이 분리되어 있다.

---

## 기술 스택

| 레이어 | 기술 | 버전 |
|--------|------|------|
| Frontend | Next.js (App Router) + React + TailwindCSS v4 + shadcn/ui | Next 16, React 19 |
| 상태관리 | TanStack Query (서버), Jotai (클라이언트) | |
| Backend | FastAPI + SQLAlchemy (async) + Alembic | FastAPI 0.115+, SA 2.0+ |
| AI Runtime | LangChain 1.x + LangGraph 1.x + **deepagents** + LangSmith | `create_deep_agent` 기반 |
| 인증 | JWT (HS256) + HttpOnly Cookie + CSRF double-submit | ADR-016 |
| 암호화 | Cipher V2 — HKDF-SHA256 + AES-256-GCM, multi-key rotation | ADR-009 |
| DB | PostgreSQL 16 (docker-compose) | |
| 스케줄러 | APScheduler 3.x | |
| 패키지 매니저 | uv (backend), pnpm (frontend) | |
| 런타임 버전 | Python 3.12 (uv 자동 설치), Node 22 (`.node-version`) | |

---

## 프로젝트 구조

```
natural-mold/
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI app factory + lifespan (시드, 스케줄러, checkpointer)
│   │   ├── config.py            # pydantic-settings (.env 기반)
│   │   ├── database.py          # async engine + session
│   │   ├── dependencies.py      # get_db, get_current_user, require_super_user, verify_csrf
│   │   ├── scheduler.py         # APScheduler 싱글턴 (MCP health polling, refresh token GC 등)
│   │   ├── models/              # SQLAlchemy ORM (user, agent, skill, mcp_server, credential, ...)
│   │   ├── schemas/             # Pydantic request/response 스키마
│   │   ├── routers/             # FastAPI 라우터 (agents, tools, skills, mcp, credentials, auth, ...)
│   │   ├── services/            # 비즈니스 로직 레이어
│   │   ├── auth/                # ADR-016 멀티유저 인증 (JWT, refresh token rotation, CSRF)
│   │   ├── security/            # Cipher V2 (HKDF-SHA256 + AES-256-GCM, multi-key rotation)
│   │   ├── credentials/         # 자격증명 시스템
│   │   │   ├── definitions/     # 22개 credential type 정의 (LLM, 검색, MCP, k-skill 계열 등)
│   │   │   ├── service.py       # CRUD + field_keys 캐시 (ADR-007)
│   │   │   ├── interpolation.py # {{$credentials.x}} 보간 (resolve_deep)
│   │   │   └── external_secrets/ # Vault/ENV resolver (feature flag 기반)
│   │   ├── skills/              # Skill 시스템 (text + .skill package)
│   │   │   ├── service.py       # CRUD + 파일시스템 (data/skills/<id>/)
│   │   │   ├── packager.py      # .skill ZIP extract (symlink/zip-slip/null-byte 방어)
│   │   │   ├── inspector.py     # SKILL.md frontmatter parse
│   │   │   ├── runtime.py       # build_skills_for_agent (AgentSkillLink → descriptor)
│   │   │   └── prompt.py        # build_skills_prompt (LLM에 skill 존재 알림)
│   │   ├── mcp/                 # MCP 통합
│   │   │   ├── client.py        # connect_and_list (transports: stdio/sse/streamable_http)
│   │   │   └── discovery.py     # tool 발견 + credential 보간 + last_seen_at upsert
│   │   ├── agent_runtime/       # AI 실행 엔진 (deepagents 기반)
│   │   │   ├── executor.py      # compatibility facade (runtime split exports)
│   │   │   ├── runtime_config.py # AgentConfig + RuntimeComponents
│   │   │   ├── runtime_component_builder.py # model/tools/skills/memory/subagents 조립
│   │   │   ├── agent_stream_runner.py # stream/invoke 실행 + hooks/Langfuse
│   │   │   ├── skill_executor.py # execute_in_skill subprocess runner
│   │   │   ├── mcp_tool_loader.py # MCP runtime tool loading
│   │   │   ├── model_factory.py # LLM 인스턴스 + GPT-5/Anthropic quirks (ADR-014)
│   │   │   ├── tool_factory.py  # builtin/registry/MCP 도구 빌더
│   │   │   ├── middleware_registry.py # 22개 미들웨어 카탈로그 (auto/explicit/provider 분리)
│   │   │   ├── streaming.py     # LangGraph → SSE (W3-out 부분 플러시)
│   │   │   ├── checkpointer.py  # AsyncPostgresSaver
│   │   │   ├── credential_resolution.py # LLM credential 3단계 우선순위 (ADR-013)
│   │   │   ├── builder_v3/      # 대화형 에이전트 생성 그래프
│   │   │   ├── assistant/       # Assistant panel agent/tools
│   │   │   ├── mcp_client.py    # MCP wrapper (app.mcp.client에 위임)
│   │   │   ├── trigger_executor.py # 스케줄 트리거 실행 (invoke 모드, HiTL 비활성)
│   │   │   ├── naver_tools.py   # 네이버 검색 API 도구
│   │   │   ├── google_tools.py  # Google Custom Search 도구
│   │   │   └── google_workspace_tools.py # Gmail, Calendar, Chat Webhook
│   │   └── seed/                # 시드 데이터 (모델, 템플릿, 시스템 도구, bootstrap_from_env)
│   ├── alembic/                 # DB 마이그레이션 (M1 ~ M69)
│   ├── tests/                   # pytest (aiosqlite in-memory)
│   ├── scripts/                 # 유틸리티 (migrate_mock_to_real_user, google_oauth_setup, ...)
│   ├── pyproject.toml
│   └── .env.example             # 환경변수 템플릿
│
├── frontend/                    # Next.js 16 + React 19 (App Router)
│   ├── src/
│   │   ├── app/                 # 라우트 (/, /agents, /tools, /skills, /mcp-servers, /credentials, /usage)
│   │   ├── components/          # ui (shadcn), layout, agent, chat, tool, shared
│   │   ├── lib/                 # api, hooks (TanStack Query), stores (Jotai), sse, types
│   │   └── hooks/
│   ├── package.json
│   └── AGENTS.md                # Next.js 16 주의사항
│
├── docs/
│   ├── TASKS.md                     # 태스크 목록
│   ├── PRD.md                   # 제품 요구사항 정의서
│   ├── PRD-screens.md           # 화면별 와이어프레임
│   ├── ARCHITECTURE.md          # 시스템 아키텍처
│   ├── design-docs/             # ADR + 설계 스펙 (adr-001 ~ adr-019, 멀티유저 UI spec 등)
│   ├── tool-setup-guide.md      # 프리빌트 도구 API 키 설정 가이드
│   └── marketplace-resources-prd.md # Agent/MCP/Skill 마켓플레이스 PRD + 구현 상태
│
├── docker-compose.yml           # PostgreSQL + Backend + Frontend
└── .node-version                # Node 22 핀 (nvm/fnm/asdf 호환; Python은 uv가 관리)
```

---

## 로컬 개발 환경 세팅

### 사전 요구사항

- [uv](https://docs.astral.sh/uv/) 설치 (Python 3.12 자동 프로비저닝 + backend 의존성)
- Node.js 22 + [pnpm](https://pnpm.io/) (프론트엔드; `.node-version`에 `22` 핀)
- Docker Desktop (PostgreSQL용)

### git worktree 에서 작업 시

`backend/.env` 는 `.gitignore` 라 worktree 마다 별도 파일이 필요하지만, ground
truth 는 main checkout 의 `backend/.env` 하나로 유지해야 한다 (같은 PG DB +
같은 `ENCRYPTION_KEYS` 라야 기존 credential 복호화 정상 + `JWT_SECRET` 공유로
세션도 share 됨). worktree 진입 후 1회만 실행:

```bash
bash scripts/worktree-setup.sh
```

스크립트는 멱등 — `backend/.env` 가 main 의 `.env` 로 symlink 되어 있는지
확인하고, 없으면 생성한다. 또한 `uvicorn --reload` 가 publish/install 시
`data/` 디렉토리 변경을 자동 reload 트리거하지 않도록 `--reload-dir app` 추가
권장 안내도 출력한다.

### 1. 런타임 준비

- Python 3.12 — `uv sync`(3단계) 시 자동 다운로드되므로 별도 설치 불필요
- Node 22 — 시스템 패키지·nvm·fnm 등으로 설치 (`.node-version`에 `22` 핀)

### 2. DB 실행

```bash
docker-compose up -d postgres
# PostgreSQL: localhost:5432, user=moldy, pass=moldy, db=moldy
```

### 3. Backend

```bash
cd backend
cp .env.example .env  # API 키 + ENCRYPTION_KEYS / JWT_SECRET 설정
uv sync               # 의존성 설치 (.venv 자동 생성)
uv run alembic upgrade head   # DB 마이그레이션 (M69까지)
uv run uvicorn app.main:app --reload --port 8001
# → http://localhost:8001/docs (Swagger UI)
# 시작 시 시드 데이터 자동 삽입 (모델, 템플릿, ENV → system credentials bootstrap)
```

### 4. Frontend

```bash
cd frontend
pnpm install
pnpm dev
# → http://localhost:3000
# Backend URL: NEXT_PUBLIC_API_BASE_URL=http://localhost:8001 (.env.local)
```

### 5. 테스트

```bash
cd backend
uv run pytest               # 전체 테스트 (aiosqlite in-memory, DB 불필요)
uv run pytest tests/test_agents.py  # 개별 파일
uv run pytest tests/integration -m integration  # integration (직렬 전용, -m 필수)
uv run ruff check .         # 린트
```

`tests/integration/`은 conftest가 `integration` 마커를 자동 부여하고 기본
addopts(`-m 'not integration'`)가 제외하므로, **개별 파일 실행에도 `-m
integration`이 필수**다 — 없으면 전량 deselect되어 "no tests collected"(exit 5)로
끝난다.

빠른 전체 테스트가 필요하면 기본 설정을 바꾸지 않고 pytest-xdist를 임시로
사용한다. 저사양/CI에서는 `-n 4`부터 시작하고, 고사양 로컬에서는 `-n 8`까지
올려도 된다. `-n auto`는 worker가 과하게 늘어 오히려 느릴 수 있다.

```bash
cd backend
uv run --with pytest-xdist pytest -q -n 4
```

```bash
cd frontend
pnpm build                  # 타입 체크 + 빌드
pnpm lint                   # ESLint
```

#### E2E 포트/DB 격리 (throwaway 스택)

기본 포트(3000/8001/5432)를 다른 프로젝트가 점유 중이면 throwaway 스택으로 격리해 실행한다:

```bash
# 1) throwaway Postgres (예: 호스트 5433)
docker run -d --name moldy-e2e-pg -p 5433:5432 \
  -e POSTGRES_DB=moldy -e POSTGRES_USER=moldy -e POSTGRES_PASSWORD=moldy postgres:16-alpine

# 2) 마이그레이션 — throwaway DB에만 직접 실행 (공유/main DB 금지)
cd backend && DATABASE_URL='postgresql+asyncpg://moldy:moldy@localhost:5433/moldy' \
  uv run alembic upgrade head

# 3) E2E 실행 (playwright webServer가 backend+frontend 자체 기동)
cd frontend && \
E2E_FRONTEND_PORT=3100 E2E_BACKEND_PORT=8101 \
DATABASE_URL='postgresql+asyncpg://moldy:moldy@localhost:5433/moldy' \
DATABASE_URL_SYNC='postgresql://moldy:moldy@localhost:5433/moldy' \
RATE_LIMIT_ENABLED=false E2E_TEST_HELPERS_ENABLED=true \
pnpm exec playwright test e2e/<spec>.spec.ts
```

주의:

- `DATABASE_URL_SYNC`는 `DATABASE_URL`에서 파생되지 않는 **별도 설정**이다
  (`backend/app/config.py`). LangGraph checkpointer가 이 값을 쓰므로 **둘 다**
  오버라이드해야 한다. 하나만 바꾸면 checkpointer가 기존 DB를 바라보다
  PoolTimeout으로 백엔드 기동에 실패한다.
- checkpointer의 psycopg `AsyncConnectionPool`은 `CHECKPOINTER_POOL_MIN_SIZE`
  / `CHECKPOINTER_POOL_MAX_SIZE`로 조정된다(기본 1/10). 슬로우 스트리밍 런이나
  평가 런이 동시에 많이 돌면 백엔드 전체가 직렬화되어 무관한 요청까지 timeout
  날 수 있다. `--repeat-each` 스트레스 실패는 이 공유 풀/DB 부하가 원인일 수
  있으니 origin/main 대조 실행으로 분리 판단할 것.
  (UI 단언 타임아웃 영향은 `frontend/AGENTS.md` 참고.)
- 백엔드를 직접 띄우고 `reuseExistingServer`로 재사용할 때는 playwright의
  webServer 커맨드가 자동 주입하던 플래그가 빠진다. **`E2E_SCRIPTED_MODEL_ENABLED=true`**
  (키리스 scripted 모델)와 **`E2E_SEED_USER_ENABLED=true`**(seeded super_user —
  operator 전용 화면(system LLM/credentials, audit 등) 테스트에 필수; global-setup의
  register fallback은 일반 유저만 만든다)를 직접 켜야 한다.

---

## 아키텍처 패턴

### Backend: Router → Service → Model

```
Router (routers/)      → HTTP 엔드포인트, 요청/응답 변환, 권한 가드
Service (services/)    → 비즈니스 로직, DB 쿼리
Model (models/)        → SQLAlchemy ORM
Schema (schemas/)      → Pydantic 입출력 스키마
```

- 모든 DB 접근은 async (`AsyncSession`)
- 의존성 주입: `Depends(get_db)`, `Depends(get_current_user)`, `Depends(require_super_user)`, `Depends(verify_csrf)`
- 인증: JWT(HS256) + HttpOnly Cookie(`moldy_at`, `moldy_rt`, `moldy_csrf`). `Authorization: Bearer` 헤더도 지원
- 권한 모델: `is_super_user` boolean (RBAC 확장은 후속). 시스템 리소스(`is_system=True`, `user_id IS NULL`) 관리는 super_user 전용

### Backend: AI Runtime (agent_runtime/)

```
executor.py                → compatibility facade (분리 모듈 re-export)
runtime_config.py          → AgentConfig + RuntimeComponents
runtime_component_builder  → model/tools/skills/memory/subagents + create_deep_agent 준비
agent_stream_runner        → stream/invoke 실행, hooks, Langfuse context
skill_executor             → execute_in_skill subprocess runner
mcp_tool_loader            → MCP runtime tool loading
model_factory              → provider별 LLM 인스턴스 (OpenAI/Anthropic/Google/OpenRouter/openai_compatible)
tool_factory               → builtin/registry 도구 빌더 + shared HTTP client
middleware_registry        → 22개 미들웨어 (deepagents auto-injected vs 명시 인스턴스)
streaming                  → LangGraph 이벤트 → SSE + trace/artifact/usage capture
checkpointer               → AsyncPostgresSaver (thread_id별 상태 영속화)
credential_resolution      → LLM credential 우선순위 (직접 binding > 모델 기본 > provider 단일 매칭)
trigger_executor           → 스케줄 트리거 (invoke 모드, ask_user/HiTL 비활성)
```

- 도구 타입: `builtin:*` (web_search, web_scraper, current_datetime), `registry`(Tool 모델의 definition_key 기반), `mcp`(AgentMcpToolLink)
- MCP 클라이언트: MCP SDK(mcp 2.x, FastMCP 4)는 **`app/mcp/sdk.py`에서만** import한다(D12, `tests/test_mcp_sdk_boundary.py`). `MCP_GATEWAY_ENABLED`이면 외부 MCP 연결은 전부 mcp-runtime `/relay`로 가고(D10, `app/mcp/gateway.py`), 새로 발견되거나 바뀐 도구는 서버 관리자 승인 전까지 에이전트에 보이지 않는다(D11, `app/mcp/review.py`). 호출 판정은 `mcp.tool_call` 감사로 남는다(`app/mcp/decisions.py`).
- Deep Agents 비공개 심볼(`_`로 시작하는 이름이나 모듈)은 **`app/agent_runtime/deepagents_private.py`에서만** import한다(D1, `tests/test_deepagents_private_boundary.py`가 위치와 시그니처를 잠근다). `pyproject`는 0.7 범위를 허용하므로, 업그레이드에서 이 테스트가 깨지면 호출부의 의미를 확인한 뒤에만 시그니처 표를 고친다. 루트 미들웨어 슬롯 순서는 `tests/agent_runtime/test_root_stack_slots.py`의 표가 잠근다. 연결 가드가 승인 슬롯을 차지하므로 `interrupt_on`을 바꾸는 새 단계는 `settle_connection_guard_approval` 앞에 둔다.
- Skill 시스템: 선택된 skill만 `/runtime/<thread_id>/.../skills/` 가상 경로에 노출한다. LLM은 `read_file`로 `SKILL.md`를 먼저 읽고 지시를 따른다.
- Skill subprocess 실행: **`execute_in_skill` 도구**는 `skill_executor.py`에 있으며 Python 스크립트 allowlist, timeout, output dir, credential env injection, redaction 계약을 사용한다.
- HiTL 기본 인터럽트: `execute_in_skill`처럼 위험 메타데이터가 있는 도구는 별도 미들웨어 설정 없이 **기본 `interrupt_on` 정책**이 붙는다 (`runtime_component_builder._default_interrupt_on_from_tools`). 즉 skill을 붙인 에이전트는 도구 실행 전 승인 카드에서 멈춘다 — HiTL을 켜려고 `middleware_configs`를 직접 짤 필요 없다 (명시 `human_in_the_loop` 설정은 정책 override일 뿐). 사람이 지켜보지 않는 실행(예약, Agent API)은 같은 승인 정책을 **호출 단위로** 적용한다: 예약과 Agent API 배포의 `approval_policy="inbox"`는 표준 인터럽트로 멈춰 승인함을 기다리고(실행은 `interrupted`, 예약 실행·API 실행은 `waiting`, 재개된 실행이 끝나면 `app/approvals/waiters.py`가 정리; 결정 없이 취소된 요청은 기다리던 실행을 `failed`로 끝낸다), `"blocked"`와 Agent API 스트림·호환 엔드포인트는 그 호출에만 `{status: "blocked", ...}` 결과를 돌려준다(`app/approvals/unattended.py`, `app/approvals/api_runs.py`). 승인 요청은 대화 카드와 승인함(`/api/approvals`) 어디서 결정하든 `approval_requests` 행의 compare-and-set으로 한 번만 반영된다(`app/approvals/service.py`). 워크플로 승인 노드는 `kind="business"` 행으로 승인함에 들어오고 `conversation_id`·`run_id`가 없다(대기 단계 `workflow_step_run_id`를 가리킴, `app/workflows/approvals.py`) — 승인 요청을 읽는 새 코드는 `kind`로 갈라 대화 없는 행을 다룰 것. 워크플로 에이전트 단계 안의 도구 승인은 채팅 재개 경로(`input.respond`)로 재개되며, 그 경로가 설정을 다시 만든 뒤 `tool_waits.adapt_resume`이 노드 출력 형식을 되살린다 — 재개 경로의 설정 조립을 바꿀 때 이 훅을 건너뛰지 말 것(`tests/test_workflow_tool_waits.py`가 호출 순서를 잠근다). 긴급 중지(`app/approvals/emergency.py`)는 `create_run_from_locked_proof`와 MCP 호출에서 막는다.
- Generated file 규칙: user-visible 파일은 `/conversations/<thread_id>/...` 아래에 쓰게 유도하고 M59 `conversation_artifacts`로 인덱싱한다.
- 첨부 연결: 채팅 첨부(`POST /api/uploads`)는 전송 시 `chat_service.link_attachments_to_conversation`로 **대화에만** 연결되고 `message_attachments.message_id`는 null로 남는다. messages API는 message_id가 있는 첨부만 hydrate하므로 **첨부는 메시지 응답에 echo되지 않는다** — 검증/렌더는 업로드 행 자체(또는 conversation 단위)로 다뤄야 한다.

### Frontend: API Client → TanStack Query → Component

```
lib/api/        → fetch 래퍼 (도메인별 파일)
lib/hooks/      → useMutation, useQuery 래핑
lib/stores/     → Jotai atoms (채팅 메시지, 사이드바 상태 등)
lib/sse/        → EventSource 기반 SSE 스트리밍
lib/types/      → Backend 스키마와 1:1 대응하는 TS 타입
```

- 서버 상태(API 데이터) → TanStack Query
- 클라이언트 상태(UI 로컬) → Jotai
- SSE 스트리밍: 채팅 응답을 실시간으로 수신

### Next.js 16 주의사항

> **이 프로젝트는 Next.js 16을 사용한다.** 기존 Next.js와 API/컨벤션이 다를 수 있다.
> 코드 작성 전 반드시 `frontend/node_modules/next/dist/docs/`의 가이드를 확인할 것.

---

## DB 스키마 (핵심 테이블)

| 테이블 | 설명 |
|--------|------|
| `users` | 사용자 (hashed_password, is_active, is_super_user, login tracking, lockout) |
| `refresh_tokens` | JWT refresh token whitelist (rotation + replay detection) |
| `agents` | AI 에이전트 (system_prompt, model_id, llm_credential_id, model_fallback_list) |
| `agent_tools` | 에이전트-도구 연결 |
| `agent_skills` | 에이전트-skill 연결 + `config`(credential binding override) |
| `agent_mcp_tools` | 에이전트-MCP 도구 연결 |
| `agent_subagents` | parent agent → child agent delegation |
| `agent_triggers`, `agent_trigger_runs` | 스케줄 트리거와 실행 이력 |
| `models` | LLM 모델 정의 (provider, model_id, default_credential_id) |
| `tools` | 도구 (definition_key, parameters, credential_id, `is_system`) |
| `skills` | Skill (kind=text|package, storage_path, content_hash, version, package_metadata) |
| `mcp_servers` | MCP 서버 (transport, url/command, env_vars, headers, credential_id, `is_system`, health_status) |
| `mcp_tools` | MCP 서버에서 발견된 도구 (input_schema, enabled, last_seen_at) |
| `credentials` | 자격증명 (definition_key, data_encrypted, key_id, field_keys, `is_system`) |
| `conversations` | 대화 세션 + active branch checkpoint |
| `message_events`, `message_event_chunks` | SSE 이벤트 스트림, streaming resume, trace correlation |
| `message_attachments`, `message_feedback` | 첨부/피드백 |
| `conversation_artifacts`, `artifact_versions` | 생성 파일 artifact와 버전 (M59) |
| `share_links` | 대화 공유 링크 (M30/M31) |
| `token_usages` | 토큰 사용량 추적 |
| `templates` | 에이전트 템플릿 |
| `builder_sessions` | 대화형 에이전트 생성 세션 (구 agent_creation_sessions) |
| `marketplace_*` | marketplace item/version/ACL/installation/publication/binding |
| `memory_*` | user/agent memory settings, records, proposals, revisions, sources, erasures (순번 15: 종류·출처·승인자, 진짜 삭제) |
| `agent_deployments`, `agent_api_*` | 외부 Agent API deployment/key/thread/run |
| `audit_events`, `daily_spend_*`, `health_check_history` | 감사, 비용 집계, health history |
| `system_llm_settings` | Builder/Assistant/Image role별 system model 설정 |

마이그레이션: `backend/alembic/versions/` (Alembic). 최신 head는 M69 (`skill_builder_sessions_v2`).

`is_system` 플래그가 있는 테이블 공통 제약: `CHECK ((is_system = false) OR (user_id IS NULL))`. 시스템 리소스는 user_id가 반드시 NULL.

---

## 환경 변수

`backend/.env.example` 참조. 최소 동작에 필요한 키:

| 변수 | 필수 | 설명 |
|------|------|------|
| `DATABASE_URL` | O | PostgreSQL async URL |
| `DATABASE_URL_SYNC` | O | PostgreSQL sync URL — LangGraph checkpointer 전용. `DATABASE_URL`에서 파생되지 않으니 DB 변경 시 둘 다 설정 |
| `ENCRYPTION_KEYS` | O | Cipher V2 마스터 키 (HKDF info=`moldy-encryption-v1`). 콤마 구분 64-char hex, 첫 번째가 활성 키. 복수 키 회전 지원 |
| `JWT_SECRET` | O | JWT HS256 서명 키 (ADR-016) |
| LLM 키 (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY` 등) | X (선택) | UI Credentials에서 등록 권장 (ADR-013). ENV에 있으면 dev에서 system credential로 bootstrap, production은 skip |
| 나머지 (Naver, Google 등) | X | 해당 도구 사용 시에만 필요 |

ENV에서 자동으로 생성되는 `is_system=True` credentials는 production 환경에서는 자동 생성을 건너뛰고, super_user가 직접 관리한다.

---

## 자격증명 시스템 (ADR-007/009/013)

- **Cipher V2** (`app/security/cipher.py`): HKDF-SHA256 → AES-256-GCM. Blob 구조 `[ver 1B | salt 32B | tag 16B | ciphertext]`, Base64 인코딩
- **Multi-key rotation**: `credentials.key_id`로 활성 키 식별, 복호화는 모든 candidate 키 시도. APScheduler가 주1회 `rotate_credentials_to_active_key` 실행
- **field_keys 캐시** (ADR-007): list API에서 N+1 복호화 회피. 키 이름만 JSON 컬럼에 저장
- **definition_key 등록**: `app/credentials/definitions/__init__.py`에서 22개 등록 (LLM, Google/Naver, HTTP, MCP secret/OAuth2, SRT/KTX/Forest Trip/KIPRIS/DART/ODsay/Coupang/K-Skill Proxy 등)
- **LLM credential 우선순위** (ADR-013): ENV fallback → system credentials → user credentials
- **외부 secret resolver** (`external_secrets/`): `__external__:<provider>:<ref>` 마커로 Vault/ENV 동적 해석 (feature flag)
- **시스템 credential 분리** (M36, M39): `is_system=True && user_id IS NULL`. 일반 사용자는 `/api/credentials`로 보이지 않고 super_user 전용 system credential 화면/API로 관리

---

## 빌트인 도구 시스템

시스템 도구(`is_system=True`)는 서버 시작 시 자동 시드된다.

| 도구 | 타입 | 필요 키 |
|------|------|---------|
| Web Search (DuckDuckGo) | builtin:web_search | 없음 |
| Web Scraper | builtin:web_scraper | 없음 |
| Current DateTime | builtin:current_datetime | 없음 (Seoul TZ) |
| Naver 검색 (5종) | registry | naver_search credential |
| Google 검색 (3종) | registry | google_search credential |
| Google Chat Webhook | registry | URL credential |
| Gmail (2종) | registry | google_workspace_oauth2 |
| Calendar (3종) | registry | google_workspace_oauth2 |

서버 키가 설정되지 않은 도구는 에이전트별 credential을 개별 제공할 수 있다. 도구 카탈로그(`ToolDefinition`)는 **메모리 기반 registry**(`app/tools/registry.py`)에서 운영자가 코드로 정의한다.

---

## 개발 컨벤션

### Git

- 커밋 메시지: `<type>(<scope>): <subject>` (영문, 명령형)
- 브랜치: `feature/{task-name}`, `fix/{issue}`, `refactor/{target}`
- main 직접 커밋 금지, feature 브랜치에서 작업 후 머지

### Backend

- 타입 힌트 필수 (함수 시그니처, 반환 타입)
- async/await 패턴, `select()` 구문
- 린터: ruff (line-length=100, target=py312)
- 테스트: pytest + aiosqlite in-memory (PostgreSQL 불필요)
- 새 테이블 추가 시 Alembic 마이그레이션 필수
- Ownership 검증: enumeration oracle 방지 — 없음(404)과 권한 없음(403) 응답을 외부로 동일하게 통일
- **소유권 게이트 의존성(`owned_conversation` 등)을 mutation 라우트에 붙일 때는 decorator `dependencies=[...]`가 아니라 `verify_csrf` 파라미터 *뒤* 파라미터 의존성으로 배치할 것.** FastAPI는 decorator 의존성을 파라미터 의존성보다 먼저 실행하므로 decorator에 얹으면 "CSRF 403 → 소유권 404" 순서가 뒤집힌다(PR #292). CSRF 없는 GET 라우트만 decorator 게이트를 쓴다. 새 conversation-scoped 라우트는 인라인 소유권 체크 대신 이 의존성을 쓰고, `tests/test_multiuser_isolation.py`의 게이트 매트릭스 테스트에 라우트를 추가해 교차 사용자 404 계약을 잠근다. 예외 계약(`resume_not_found` 등 다른 에러 코드가 나가야 하는 경로, path param 이름이 다른 헬퍼 공유 경로)은 전환하지 말고 이유를 주석으로 남긴다. 또한 Depends 전환은 **미소유 대화 + invalid body가 422→404로 바뀌는 내재적 순서 변화**(body 검증은 항상 sub-dependency 이후)를 동반한다 — 미소유 리소스에 validation oracle을 닫는 의도된 계약이며 게이트 매트릭스 테스트가 잠근다.
- **Trace/로그 redaction은 키 이름 substring 매칭에 의존하지 말 것.** substring 매칭은 over-redaction(`session_id`/`token_count`/`possession`/`my_secretary`가 모두 가려짐)과 leak(키 없는 `Bearer ...`, `{name,value}` 헤더 직렬화, `moldy_at=...` 비표준 토큰, URL 임베디드 credential 통과)을 동시에 유발한다. 단어 경계 패턴 + 헤더 키 정확 매칭으로 좁히고, 가능하면 **실제 주입된 credential 값 목록 기반 마스킹**을 보조 레이어로 둔다. usage 메트릭(`*_tokens`, `token_count`)은 명시적으로 safe 처리. 단, 단어 경계 매칭은 camelCase 키(`sessionToken`/`xApiKey`)를 놓치므로 **키 정규화(camelCase→snake)** 후 매칭한다. 값 매칭 정규식은 **와일드카드 겹침(`[A-Za-z0-9_-]*FRAG[A-Za-z0-9_-]*`)으로 ReDoS**(catastrophic backtracking; 영속화·SSE 스트리밍 hot path에서 공격자 제어 blob에 도달)를 유발하니, 키를 길이 상한(`{1,64}`) 단일 식별자 클래스로 잡고 sensitive 판정은 콜백에 위임하며, **타이밍 회귀 테스트(긴 식별자 blob이 1초 이내)**로 방어한다.
- **값 기반 마스킹은 dict 값뿐 아니라 dict 키에도 적용하고, 시크릿 수집은 `{name,value}` 헤더 shape를 인식할 것.** ① tool/API 응답이 주입된 시크릿을 객체 **키**로 echo하면 값만 재귀하는 마스커는 키에 평문을 남긴다 — Mapping 재귀에서 str 키에도 exact-substring 치환(`str.replace`, ReDoS 무관)을 적용한다. ② 시크릿 수집기가 리스트의 모든 str leaf를 적재하면 `[{"name":"Authorization","value":"Bearer..."}]`에서 헤더 **이름**(`Authorization`)까지 시크릿으로 수집돼 정상 산문이 over-redaction된다 — `{name|key|header, value}` shape는 `value`만 적재한다.
- **읽기/폴링 엔드포인트의 시크릿 수집은 런 준비(run-prep) 전체를 재실행하지 말 것.** `GET /messages`·`GET /threads/{id}/state`는 활성 대화당 반복 폴링되는데, `resolve_agent_context`(재귀 subagent 조립 + 런 identity 해석)를 그대로 쓰면 폴마다 N+ eager load·전체 credential 복호화가 돌아 폴 빈도에 비례해 비용이 폭증한다. **경량 agent-only 수집**(단일 `select(Agent)` + `build_tools_config`)을 read/poll·state·messages 경로가 **공유**한다(`chat_service.collect_conversation_secret_values`). 단, 시크릿 set 자체에 상한을 두어 **drop하지는 말 것** — 누락은 under-masking(누출)이라 O(secrets) 비용보다 위험하다.
- **기억 쓰기는 `memory_writes.write_memory` 한 경로로만 할 것(순번 15, `docs/exec-plans/active/memory-policy-plan.md`).** 검사(`memory_checks`: 위험 개인정보·가명 토큰 거부, 민감·연락처·지시문·타인 표시) → 삭제된 문장 차단(회사별 HMAC `memory_digest`) → 정확한 중복 → 판정(`memory_policy.decide_record_write`: 승인 모드 × 실행 경로 × 출처) 순서를 건너뛰는 새 쓰기 경로를 만들지 말 것. 출처(`origin`)는 서버가 정한다: `user_stated`는 메모리 화면에서 사람이 쓴 것뿐이고, 모델 도구는 `InjectedState`로 대화 메시지를 보고 외부 내용(도구·첨부·압축 요약)이 있었으면 `tool_derived`(대화에 `memory_external_content_at` 표시가 남아 계속 유지). 읽기·쓰기 가능 여부는 `AgentConfig.run_path`(`memory_paths.memory_access`)로 판단하고, 재개된 실행은 맨 처음 실행의 경로를 따른다(`origin_run_path`). 회사·개인 테넌트는 설정 키가 같고 기본값만 다르다(`memory_policy_defaults`) — 테넌트 종류로 기능을 나누지 말 것. 삭제는 `memory_lifecycle.purge_records`를 거쳐 이력·근거·제안 문장까지 지운다. **기억은 시스템 프롬프트에 목록으로 넣지 않는다(PR-B2).** 프롬프트에는 규칙과 프로필 문서(`memory_profile`)만(예약 실행은 재개 체인 첫 실행으로 찾은 그 예약의 예약 메모도 — `memory_service.trigger_of_run`; 예약 끝 "최근 상태" 제안은 `memory_trigger_memo`가 근거 대조한 줄만, 항상 제안), 기억은 `memory_recall`의 자동 회상(루트 에이전트 전용 `MemoryRecallMiddleware`, 최신 사용자 메시지 앞의 일회성 메시지로 체크포인트·이벤트에 남지 않음)과 `search_memory`로만 닿는다. 회상은 재개 체인의 첫 실행 기준으로 한 번 계산해 다시 쓰고, 원점수 기준(`KEYWORD_FLOOR`, 모델별 `VECTOR_FLOORS`)을 못 넘으면 아무것도 넣지 않는다. 기억 내용을 돌려주는 새 도구는 `protocol_redaction.MEMORY_RESULT_TOOL_NAMES`에 등록한다. **정리 작업(`memory_consolidation`)은 기억 문장을 새로 쓰지 않는다**: 모델은 ID와 동작만 고르고, 합친 문장은 서버가 원문을 그대로 이어 만들며, 프로필 줄은 근거 기억에 있는 숫자·날짜·영문 이름만 쓴다(`grounded_line`). 사람이 확인한 기억을 대체·삭제하는 것과 모순 대체·근거 불일치 철회는 항상 개별 승인이다(`bulk_eligible`). 설계는 ADR-025.
- **기억(memory) 내용을 싣는 custom 이벤트를 새로 만들면 반드시 `protocol_redaction._redact_custom_event`의 매처에 등록할 것.** 영속 경로(`protocol_persistence`)는 `redact_memory=True` 기본값으로 memory 이벤트의 content를 `<redacted>` 마스킹하지만 **이름 기반 매처라 새 이벤트는 자동으로 걸리지 않는다** — 등록을 빼먹으면 사용자 기억이 message_events/공유 스냅샷에 평문으로 영속된다(W2-3 `moldy.memory_recalled`에서 발견). 프론트는 리로드 시 brief id로 소유자 전용 메모리 API를 재조회해 내용을 복원한다(memory-tool-ui의 proposal 재조회와 동일 계약).
- **HITL edit resume에서 `edited_action.name`은 백엔드가 pending action의 positional index로 채운다** (`conversation_agent_protocol_resume_redaction.py`). 프론트가 보낸 name은 advisory이며 무시된다 — 사용자가 승인 카드에서 본 슬롯의 도구명으로 실행되어 **도구 치환(tool substitution)을 막는다**. 프론트는 name을 생략할 수 있으나(백엔드가 채움), 매칭 raw action이 없어 name을 확정하지 못하면 **fail-closed**(그냥 통과시키면 langchain이 `edited_action["name"]`를 하드 subscript로 읽어 KeyError로 resume 크래시). 완화된 early-return 게이트는 **모든 edit**이 복원 경로를 타게 해 name-fill이 항상 수행되게 한다. redacted 시크릿 복원은 `value == "<redacted>"` **정확 일치**만 하므로, 시크릿은 필드 값 전체를 `<redacted>`로 잠가 정확-일치 경로로 수렴시킨다(값 내부 부분 마스킹은 복원 못 함).
- **히든 리소스(`agents.runtime_profile != 'standard'`) 필터는 "목록/집계 표면"만이 아니라 모든 에이전트 resolution 경로에 적용할 것** — 이름 기반 해석(블루프린트 `Agent.name.in_`), 트리거 생성(`_ensure_agent_fixed_for_trigger`), 어시스턴트 쓰기 도구(add_subagent)처럼 UUID/이름으로 직접 도달하는 형제 경로가 필터를 빼먹으면 히든 불변식이 부분 붕괴한다(스킬 빌더 리뷰에서 트리거 경로 발견 — 트리거는 빌더 분기·System LLM 재해석도 우회함). 새 runtime_profile 소비 경로를 추가하면 전수 grep로 형제 경로를 함께 닫는다.
- **취소 시에도 반드시 실행돼야 하는 정리(claim/락 해제 등)는 `except Exception`으로는 부족하다.** `asyncio.CancelledError`는 BaseException이라 도구/서비스의 광역 Exception 캐치를 전부 통과한다 — 런 stop이 finalize 도중 도달하면 CONFIRMING 잠금이 잔존했다(3차 리뷰). 명시적 `except asyncio.CancelledError` + `asyncio.shield(cleanup)` + 재전파로 처리하고, cleanup은 **자체 세션**(요청 세션은 teardown 중일 수 있음)과 원자적 조건부 UPDATE로 커밋을 보장한다.
- **enum 상태를 선언하면 그 상태로 전이하는 경로가 실제로 wire되어 있는지 확인할 것.** `skill_builder_sessions.abandoned`는 GC 삭제 대상으로 선언됐지만 전이 경로가 전무해 이탈 세션 워크스페이스가 영구 누수했다 — 상태 기계에 노드를 추가할 때 진입 간선 없는 노드는 죽은 GC 규칙이 된다.
- **디스크 트리를 zip/패키지로 수거하는 경로는 ① 순회 중 `st_size` 누적으로 크기 상한을 fail-fast하고(추출 시점 가드는 zip을 이미 메모리에 다 만든 뒤라 늦다) ② async 컨텍스트에서는 `anyio.to_thread`로 오프로드할 것.** 스킬 빌더 finalize 디스크 zip에서 text 어댑터의 2MB/파일 캡이 무상한 `read_bytes()`로 회귀해 초대형 워크스페이스가 상한에 걸리기 전 메모리·이벤트 루프를 잡았다(Phase 1.5 리뷰). **오프로드 규칙은 같은 플로우에 새로 붙는 형제 디스크 순회(보조 스캔 등)에도 적용**되고 — 규칙을 만든 커밋 자신이 보조 스캔에서 위반했다(R2에서 발견) — 소비자가 head-N바이트만 읽는 검사라면 준비 단계(tempdir 복사·적재)도 같은 상한으로 제한한다(`scan_package`는 256KB head만 읽는데 대용량 asset을 전량 복사하고 있었다).
- **"표시/검증 계층이 skip하는 파일이 저장 소스에는 실린다"는 발산을 만들면 시크릿 스캔·가드도 저장 소스 기준으로 재정렬할 것.** finalize 스캔은 text 어댑터 재구성 tempdir 기반이라, 널바이트를 붙인 파일이 스캔은 우회하고 디스크 zip에는 실렸다 — 어댑터 밖 파일을 `scan_package`로 보조 스캔해 갭을 닫는다(`skill_draft_workspace.binary_secret_scan_issues`). 어댑터 skip ≠ 배포 제외.
- **파괴적 작업의 광역 예외→4xx 매핑은 "아무 일 없었음" 거짓말이 된다 — 변이 전 전용 예외로 좁히고 validate-then-mutate.** rollback 라우터가 `FileNotFoundError` 전체를 409("스냅샷 불가")로 매핑하자, 디스크 교체(rmtree+copytree) **이후**의 FileNotFoundError까지 409가 되어 부분 변이(디스크는 교체, DB는 롤백)가 무해한 응답 뒤에 숨었다(R5). 스냅샷 read 등 변이 이전 경로에서만 던지는 전용 예외(`SkillRevisionSnapshotMissing`)로 매핑을 좁히고, 파괴적 교체 전에 입력(zip 무결성·필수 파일)을 검증해 이 클래스를 무변이 409로 수렴시킨다. 부속 규칙: 아카이브 쓰기는 tmp+`os.replace`로 원자화(중단된 쓰기가 손상 zip을 남기면 이후 모든 열람이 BadZipFile 500), 열람 경로는 `BadZipFile`도 유실과 동일 계약으로 처리. **단 zip 손상은 open이 아니라 read에서도 터진다**(central directory는 멀쩡한데 멤버 CRC/zlib 스트림만 손상) — open만 감싸면 목록 sniff·content read·extract에서 500이 재발한다(R6). 멤버 read를 포함해 `(BadZipFile, zlib.error)`를 잡고, 파괴적 소비 전 검증에는 `testzip()`(CRC 전수)을 쓴다. "무변이 → 4xx 수렴" 검증 목록에는 하위 검증기의 거부 클래스(packager의 zip-slip/symlink, `parse_skill_md`의 frontmatter ValueError)까지 포함해야 형제 케이스와 응답이 갈라지지 않는다. **거부 클래스의 예외 계열은 추정하지 말고 MRO를 실증할 것 — 그리고 표면이 열거 불가로 판명되면 소비자 tuple 확장이 아니라 leaf에서 계약 타입으로 정규화할 것.** `frontmatter.loads`의 YAML 파서 오류는 `yaml.YAMLError`(ValueError 아님), `UnicodeDecodeError`는 ValueError지만 다른 try 블록에서 터졌고(R7), tuple을 넓힌 다음 라운드엔 non-string YAML 키(`on:`/날짜/정수)의 `TypeError`·깊은 중첩의 `RecursionError`가 또 샜다(R8) — 열거 추격전은 수렴하지 않는다. `parse_skill_md`처럼 공유 검증기가 하위 파서를 감쌀 때 leaf에서 `except Exception → SkillMetadataError(ValueError)`로 정규화하면 모든 소비자(rollback 409, 업로드 400)가 한 번에 닫힌다. 커버리지는 예외 tuple이 아니라 "깨진 입력 픽스처별 응답 코드" 테스트로 고정한다.
- **공유 목록 서비스에 기본 `limit`을 넣을 때는 전수 열거가 의미론인 소비자(retention/GC/prune)를 전수 확인할 것.** `list_revisions`에 기본 100을 넣자 retention prune이 창 밖(>100번째) 리비전을 영구히 못 보게 됐다 — 이미 pruned된 행이 창 슬롯을 차지해 자리가 나지도 않는 잠복 디스크 누수(R5). `limit: int | None`(None=무제한)을 허용하고 해당 소비자는 명시적으로 None을 넘긴다. 시간 컬럼 정렬 목록은 id 보조 정렬로 절단 경계 플랩도 함께 닫는다.
- **`os.path.expanduser` → `Path.expanduser()` 기계 전환 금지.** `Path.expanduser()`는 `$HOME` 해석 불가 시(random-UID 컨테이너, distroless) `RuntimeError`를 던지지만 `os.path.expanduser`는 입력을 그대로 반환해 후속 `exists()`가 조용히 False가 된다 — 부팅 경로(main.py/model_factory.py/http_ssl.py의 HC_SSL 번들)에서 이 발산은 **import 시점 부팅 크래시**다(PR #291 리뷰에서 발견). 해당 지점은 `Path(os.path.expanduser(...))  # noqa: PTH111` 형태를 유지한다. 잔존 스윕 후보: `skill_execution_policy.py:140`(런타임 경로라 위험도 낮음, pre-existing).
- **`app/seed/system_skill_packages/`는 marketplace seeder가 바이트 단위 content-hash 하는 vendored 자산** — lint fix든 noqa 주석이든 어떤 바이트 변경도 재배포 시 스퓨리어스 버전 범프(기존 설치본에 "업데이트 있음" 오알림)를 유발한다. 린트 위반은 파일 수정이 아니라 pyproject per-file-ignores로 처리한다(PR #291에서 RET504 등록).
- **워크플로 실행(ADR-026)은 API 프로세스가 아니라 job worker(`python -m app.jobs.worker`)의 `workflow.run` 작업에서 돈다.** 그래서 worker가 checkpointer와 기본 훅을 직접 띄운다(`app/jobs/worker.serve`) — 에이전트를 실행하는 새 작업 처리기를 더하면 API lifespan에만 있는 초기화에 기대지 말고 worker에서 돌려 볼 것(W3b에서 "Checkpointer not initialized"로 모든 에이전트 단계가 실패했고, 재수출 순환 import로 worker가 시작부터 죽었다). 진행 기록은 `workflow_step_runs` 행 하나다 — 실행 중(running)이던 에이전트 단계는 worker가 바뀌어도 **다시 실행하지 않고** 실행 행이 completed면 그 결과를, 아니면 `unknown`으로 두고 `workflow_unknown_check` 업무 승인으로 사람에게 묻는다(재실행은 새 내부 대화에서). 에이전트 단계는 시작할 때마다 `agent_node_issues`로 보관·권한·모델을 다시 확인한다. E2E 스택도 worker를 함께 띄우므로(`buildJobWorkerCommand`) 워크플로 E2E는 실제 토폴로지로 돈다.
- **워크플로 반복(ADR-026 9절)은 판단 노드의 예/아니오 갈래가 앞 단계로 되돌아가는 선 하나뿐이고, 같은 노드가 회차마다 새 단계 행(`round`)으로 쌓인다.** 단계 기록을 노드 ID 하나로 찾거나 키로 쓰는 새 코드는 회차를 고려할 것(실행 상세가 `node_id`를 React key·선택 키로 써서 회차가 겹쳤다 — 순서 `position`으로 구분). 그래프를 도는 새 코드(배치, 다음 단계 후보, 값 고르기, 검사)는 되돌아가는 선을 뺀 **forward 그래프**로 계산한다(`checks.loop_shape`, 프론트 `lib/loops.ts` — 안 그러면 반복 안의 모든 단계가 "되돌아오는" 단계로 보여 후보가 사라졌다). 참조 템플릿을 글자로 바꾸는 코드는 `previous` 표시를 잃지 않게 `{{prev:노드.필드}}`를 왕복할 것.
- **워크플로 단계 행을 읽는 새 코드는 하위 행을 거를 것.** `for_each`·`parallel`은 에이전트 실행마다 하위 행(`parent_step_id`, `node_id = <노드>.<키>`, 부모와 같은 `position`)을 둔다 — 값 계산·회차 세기·다음 단계·"마지막 단계"는 부모 없는 행(`runner._main`)으로만 한다(하위 행이 섞이면 회차가 늘고 엉뚱한 출력이 값이 된다). 하위 행 안의 승인 필요 도구는 `block`이다(부모에는 재개 지점이 하나가 아니다). 에이전트를 쓰는 노드를 더하면 `definition.agent_uses`에 넣어 핀·검사·AI 편집 에이전트 확인이 함께 따라오게 한다.
- **워크플로 에이전트 단계는 에이전트를 채팅 실행과 같은 경로(`chat_service.get_run_agent_with_tools`)로 싣는다.** 소유자 전용 `get_agent_with_tools`를 쓰면 공유받은 에이전트·공유받은 워크플로 실행이 `agent_unavailable`로 실패한다(공유 테스트에서 발견). 워크플로 자체 조회는 `authz.workflow_access`(legacy는 소유자만, enforce는 `can_run`/`can_edit`/`can_delete`)를 거치고, 실행 기록은 계속 실행자 본인 것만 본다.
- **공유 타입을 `share_targets.SHARE_TYPES`에 더할 때 OpenFGA 타입에 `can_govern`이 없으면 `transferable=False`로 둘 것** — 이전(transfer) 라우트가 없는 권한을 요구해 정책 매트릭스 테스트가 깨진다. 함께 `resource_lifecycle`·`tuple_snapshot`·`tuple_loaders`·프론트 `ShareResourceType`/`shareLevelsFor`/`RESOURCE_ROOTS`, `model.fga.yaml` 사례를 넣는다.
- **워크플로 AI 편집의 도구 스키마나 시스템 프롬프트를 넓히면 `evals/workflow_edit`를 다시 돌릴 것.** 나머지 노드로 스키마가 두 배가 되자 `gpt-5.4-mini`가 예전 사례에서 퇴보했다(설명만 하고 바꾸지 않음, 추가 전 연결, 한글 필드 이름). 서버 쪽 흡수(`NO_CHANGE` 되돌림, 노드→연결 순서 적용, 없는 것 지우기·끊기는 무시, 고쳐 보내기 2회)와 규칙 문구로 고쳤고, gpt는 실행마다 사례 하나가 흔들린다 — 보고서에 그대로 남긴다.
- **도구 승인 판정은 `app/approvals/tool_modes.decide` 한 곳에서만 한다(approval-modes-plan).** 실행 조립(`apply`)과 "실제 적용" API가 같은 함수를 쓴다 — 새 경로에서 `interrupt_on`을 따로 풀거나 조이는 규칙을 만들지 말 것. 회사 `approval`(강제)·`always_ask_tools`·`block`은 그 아래 어떤 설정도 못 바꾸고, 완화 계층(도구별·대화 허용·경로 모드)은 루트 에이전트에만 적용한다. 회사 위험 동작을 새로 읽는 코드는 `approval_relaxable`도 "묻는다"로 다룰 것(사전 컴파일 판정이 `!= "approval"`로 비교해 relaxable을 허용으로 본 사례). 실행별 고정 스냅숏(`guardrails/pinning.py`)에 회사 정책 필드를 더하면 스냅숏에도 넣는다(빠지면 재개가 다른 답을 낸다).
- **`RuntimePolicyV1`에 새 섹션을 더할 때는 기본값이면 직렬화에서 빠지게(`Field(exclude_if=...)`) 할 것** — 기존 정책의 정규 JSON·해시·대화 스냅숏이 그대로 남는다. `model_serializer(mode="wrap")`로 빼면 OpenAPI 출력 스키마가 통째로 사라진다(스냅숏 시험에서 발견). 프론트 설정 초안의 복제·비교 함수(`agent-settings-draft.ts`)도 새 섹션을 함께 다뤄야 저장 때 조용히 빠지지 않는다.
- **갓 모듈을 facade+패키지로 분해할 때는 "테스트 monkeypatch 표면"과 "프로덕션 호출 경로"가 갈라지지 않게 이동할 것.** 테스트가 `module.X`를 patch하는 심볼은 소비자가 그 모듈 바인딩을 call-time으로 읽어야 patch가 보인다 — X의 호출자가 X와 함께 새 모듈로 이동해 내부 직접 호출이 되는 순간 patch가 조용히 우회된다(테스트는 그린, 프로덕션은 다른 경로). 보존 전략 3종(Stage 3 PR #296에서 확립): ① 호출자를 facade에 남김, ② 이동한 호출자가 X를 **call-time facade import**로 조회(artifacts recorder→`_sha256_file`, runtime/models→`create_chat_model`), ③ 주입 컨텍스트로 전달(`WriteToolContext.session_factory` — 조립자가 call-time 모듈 전역을 읽어 주입). 안전 불변식 2개: call-time 역방향 import 심볼은 module-level에서 호출 금지(부분 초기화 참조), 서브모듈이 raw 심볼(`async_session` 등)을 직접 import해 주입을 우회하는지 grep 1회로 확인. 부속: APScheduler 영속 jobstore(SQLAlchemyJobStore)는 job 콜러블을 `module:qualname`으로 직렬화하므로 잡 본문을 서비스로 이관해도 `add_job` 대상은 `app.scheduler`의 동명 wrapper로 유지한다.
- **미들웨어 params는 `middleware_registry`의 `config_schema`가 유일한 계약이다.** 생성자 인자를 새로 쓰려면 스키마에 선언할 것 — 선언 안 된 키는 저장 때 `middleware_params_invalid`(422)이고 실행 때는 그 키만 버린다(예전엔 키 하나로 미들웨어가 통째로 빠졌다). 실행이 저장된 제한을 조용히 바꾸면 안 된다: 스키마 이전에 저장된 값은 `_RUNTIME_ONLY_PARAMS`로 그대로 존중하고 새 저장만 막는다(스키마가 좁아 PII 사용자 정의 차단이 이메일 차단으로, `run_limit: 0`이 20으로 바뀐 사례). 수정 저장은 새로 들어오거나 바뀐 항목만 검사하고 **값으로 비교**한다 — 브라우저가 `2.0`을 `2`로 돌려보내므로 JSON 텍스트 비교는 옛 에이전트의 모든 저장을 422로 만든다. 프론트는 고를 수 없는 params를 저장된 그대로 돌려보낸다(같은 타입 여러 항목 포함). 저장된 미들웨어가 실행되지 않는 조건(비활성 타입, 모델 경로가 다른 모더레이션·미들웨어 모델)은 `run_blocker` 한 곳에서 정하고 실행 준비와 준비 상태가 함께 쓴다. 호스트에서 명령을 실행하는 미들웨어(`HostExecutionPolicy`)는 카탈로그에 다시 열지 말 것.
- **실행되지 않는 저장 미들웨어(`never_runs`: 모르는·비활성 타입)는 실행 판정과 패키지에서 뺀다.** lease·백그라운드 대상·채팅 복구·미들웨어 모델 해석·마켓 게시가 같은 `never_runs`를 쓴다. 저장은 막지 않고(바뀌지 않은 항목은 그대로, 새로 넣는 모르는 타입만 `middleware_unknown`) 데이터도 지우지 않는다. 목표 자동 실행 허용 목록(`goal_setup_allowed`)만은 fail-closed로 둔다. 빌더·어시스턴트가 제안하는 타입은 설정 화면 카탈로그와 같아야 한다(`is_offered` — 런타임이 직접 넣는 summarization·todo_list 등은 제외).
- **미들웨어 `provider:model`과 모더레이션은 에이전트 자신의 모델 경로로만 간다.** 실행이 가진 키(`provider_api_keys`)는 그 모델의 `base_url`에 속하므로, 키를 쓰는 새 코드는 경로(`base_urls`)도 함께 넘긴다(`same_route`와 같은 규칙). 여러 실행이 나눠 쓰는 클라이언트(`moderation_clients`)는 eviction·`clear_model_cache` 때 닫지 말고 버리기만 한다 — 실행 중인 run이 아직 들고 있다(SDK 객체가 GC되면 만든 루프에서 풀을 닫는다). 채팅 모델 캐시(`_close_cached_model`)는 아직 즉시 닫는 남은 과제다.
- **MCP 도구 이름이 겹치면 `<서버 slug>_<sha8>_<tool>`로 바꾼다(제공자 규칙 `^[a-zA-Z0-9_-]{1,64}$`, 자격증명 없음, 프로세스 간 결정적, 서버 ID 기준).** 승인·설정은 run-time 이름이 아니라 ref로 읽는다: 원래 이름이나 key로 저장된 `human_in_the_loop` 항목은 `under_run_names`로 run-time 이름에 옮기고, lease는 저장된 항목만 옮긴다(Deep Agents 기본 항목까지 옮기면 묻지 않을 승인을 묻고 무인 lease가 멈춘다). 서버 키는 scheme·host·path를 그대로 두고 userinfo·`;params`·query·헤더는 마스터 키 HMAC로만 넣는다. 로그는 `_server_label`, lease 이름은 서버 ID로 만든다(키 교체·배포에도 같은 이름).
- **Moldy 파일 권한 매처 플래그(`DOTGLOB` 포함)는 deepagents 매처와 같아야 한다** — 가드가 interrupt 경로를 Deep Agents 승인 단계가 물었다고 보고 통과시키는 전제이고, `test_the_guard_reads_each_rule_the_way_the_installed_deep_agents_does`가 잠근다. 호스트 모드 스킬 스크립트의 HOME은 실행이 읽는 스킬 복사본이라, 복사본 최상위 점 항목(`~/.netrc`, `~/.config` 등 스크립트 캐시)은 읽기 허용에서 뺀다(`_skill_copy_paths`; 저장 정책 정리기 두 곳도 정확히 이 모양만 받는다). 스킬의 curl은 `-q --globoff`로 실행하고 `file://` URL의 복사본 최상위 점 항목과 `..`은 거부한다. 서버가 쓰는 `.previews`는 대소문자와 상관없이 모델 쓰기를 막는다.

### Frontend

- TypeScript strict mode
- React 19 Server Components 우선, `'use client'` 최소화
- UI: shadcn/ui 컴포넌트 우선 사용
- any 금지 → unknown + 타입 가드
- barrel export(index.ts) 지양
- **공유 transport/인터페이스(예: `MoldyAgentServerAdapter`)에 메서드를 추가하면, 그 인터페이스를 `vi.mock`으로 흉내 내는 모든 테스트 mock을 함께 갱신할 것.** 같은 훅을 검증하는 테스트들이 각자 mock을 중복 정의하면 누락 시 일괄 회귀(`X is not a function`)가 난다 → 공유 `createMockTransport()` 헬퍼로 추출하고, 머지 전 `pnpm vitest run` **전체**(개별 파일 아님)가 그린인지 확인한다.
- **v3 HITL 인터럽트는 원본 모델 도구호출 pill과 승인 카드를 이중 렌더한다.** `appendInterruptToolCallMessages`가 승인 카드를 별도 메시지로 추가하고 원본 `execute_in_skill` 등은 스트림에 남아, 승인/거부와 모순되는 상태(빨간 ✗ "완료" 등)의 중복 pill이 생긴다 → 승인 카드가 대표하는 raw tool call은 `stripInterruptedRawToolCalls`로 숨긴다(고아 ToolMessage 포함, active+resolved 매칭, `ask_user` 제외, 리로드 시 no-op). args 매칭은 **order-insensitive(정렬) stringify**로 — 인터럽트 이벤트와 메시지 스트림은 직렬화 경로가 달라 키 순서가 갈릴 수 있다. 빈 메시지 판정은 **블록배열 콘텐츠에서 `tool_use`만 있는 메시지를 text-less로 취급**해야 한다(그냥 `length>0`이면 실 Anthropic 콘텐츠에서 빈 버블이 남음).
- **묶음/compact 카드는 시간 기반 동작(카운트다운·auto-expire)을 컨테이너로 위임한다.** per-card 카운트다운을 숨긴 채 타이머만 살리면 결정 중 조용한 자동거부가 난다. **일괄 액션("모두 승인")은 진행 중(거부/수정 중) 항목을 덮어쓰지 않게** pristine-pending 상태의 카드만 콜백 등록 대상으로 한다(안 그러면 edit 중인 카드가 원본 args로 승인됨). 기존 makeAssistantToolUI 카드를 그룹 안에서 재사용할 땐 context(`MultiApprovalContext`)로 compact 여부·일괄 콜백을 전달하고 standalone 경로는 `grouped` 가드로 완전 보존한다.
- **`useAuiState` selector는 ① reference-stable 값(원시값/시그니처 문자열)을 반환하고 ② 부분 mock state에 방어적이어야 한다.** 새 배열/객체를 반환하면 useSyncExternalStore(Object.is)가 매번 불일치로 보고 무한 리렌더("Maximum update depth")가 나고(선례: tool-group-container의 출처 집계, W2-7 컴포저 히스토리 — `\u0000` join 시그니처로 안정화), 테스트 mock state에 해당 키가 없으면 크래시한다(`collectUserHistory`는 `Array.isArray` 가드로 방어).
- **도구 결과에서 온 URL을 `<a href>`/`<img src>`로 렌더할 때는 스킴을 검증할 것.** MCP/외부 API 결과는 신뢰 경계 밖이라 `javascript:` 주입이 가능하다 — `search-results.ts`의 `sanitizeExternalUrl`(http/https만) / `sanitizeThumbnailUrl`(+로컬 상대경로, protocol-relative `//` 차단)을 재사용한다.
- **프론트 표시 redaction(`sensitive-display.ts isSensitiveDisplayKey`)도 키 substring 매칭이라 `authorization`/`credential`/`cookie`/`passwd`/camelCase를 놓친다.** 시크릿을 표시·편집하는 경로(승인 카드 등)는 이 함수만 믿지 말고 **실제 주입된 credential 값 목록 기반 마스킹을 병행**한다(백엔드 substring 함정과 동일 — 위 Backend redaction 규칙 참조).
- **tool-call UI(makeAssistantToolUI render)는 args를 스트리밍 부분 JSON으로 받는다** — 배열 필드가 문자열/객체 조각인 순간에도 렌더가 호출되므로 `Array.isArray` + item shape 가드 없이 `.map/.filter`를 부르면 실 LLM 경로에서 렌더 크래시(route 에러 바운더리로 채팅 전체 다운)가 난다. **scripted 모델은 완성 args만 방출해 E2E가 전부 그린인 채로 이 클래스를 놓친다**(M8-4 write_todos에서 발견) — 새 tool UI는 `partial-streaming-args.test.tsx`에 조각-args 회귀를 추가한다. enum성 필드(`status` 등)도 조각 문자열일 수 있어 lookup은 `?? 폴백`으로 닫는다.
- **기능/컴포넌트를 제거하면 고아 헬퍼·i18n 네임스페이스를 함께 스윕할 것.** TS/eslint/i18n 가드는 "정의됐지만 아무도 안 쓰는" 파일·키를 잡지 못한다(빌더 다이얼로그 제거 시 preview-insights/preview-model 423줄 + `skill.builderDialog` 키가 고아로 잔존). 삭제 대상의 importer를 역추적해 그 파일이 유일한 소비자였던 모듈·키까지 지운다.
- **DataTable rowSelection을 켜면 4가지를 함께 처리할 것 (아니면 조용한 데이터 발산).** ① `autoResetPageIndex: false` — 안 주면 삭제/refetch마다 1페이지로 튕겨 controlled selection의 "페이지 유지" 목적이 자기모순이 된다(범위 밖 pageIndex는 effect로 마지막 페이지 클램프). ② 데이터에서 빠진 행의 선택 키를 effect로 정리 — 서버 필터로 숨은 선택은 헤더 "전체 해제"가 도달 못 해, 필터 해제 시 유령 선택이 부활해 벌크 삭제 대상으로 재등장한다. ③ controlled 쌍(rowSelectionState + onRowSelectionStateChange)은 반쪽만 넘기면 체크박스가 무증상으로 죽으므로 dev-mode console.warn으로 강제. ④ 벌크 삭제 루프의 404는 실패가 아니라 멱등 성공(타 탭에서 이미 삭제) — failures에 넣으면 "삭제 실패" 토스트 오발.
- **TanStack Query 소비 목록의 파생 effect(prune/clamp/통지)는 "로딩 플리커"를 가드할 것.** 쿼리 키 변경(검색 키 입력·탭 전환)은 `placeholderData` 없이는 data를 잠시 빈 값으로 만든다 — 이 순간 prune effect는 전체 선택을 전멸시키고 clamp effect는 0페이지로 리셋해, R4가 고치려던 바로 그 증상을 다른 경로로 재현한다(R5에서 발견 — 수정 라운드가 만든 effect는 다음 라운드에서 재검증하라). `loading` prop으로 early-return하고, 유효성 기준은 표시용 필터(내부 검색이 반영된 row model)가 아니라 **data prop 전체**로 잡는다 — 아니면 검색으로 가려진 선택이 삭제돼 검색을 오가며 쌓는 선택 UX와 "숨은 선택 이름 열거" 계약이 죽는다. clamp deps에는 내부 columnFilters도 포함(FilterDef 경로는 filtered를 안 바꾼다). **기준 전환은 반쪽이 더 위험하다**: prune만 data 기준으로 바꾸고 통지 payload를 row model에 남기면, 선택 상태는 보존되는데 부모가 실행하는 대상에서 숨은 행이 빠져 "3개 선택 표시 / 1개만 실행"의 조용한 발산이 된다(R6) — 행 id 파생(resolveRowId)을 단일 소스로 두고 prune·notify·table이 공유하며, id 없는 행 + 선택 조합은 dev 경고로 막는다.
- **TanStack 캐시에서 시드하는 에디터는 hydrate-once 금지.** 롤백/외부 변이 후 inactive 쿼리는 stale 마킹만 되고, 에디터가 캐시 첫 값으로 hydrate-once하면 refetch 착지분을 영원히 무시한다 — 사용자는 "롤백이 안 먹었다"고 보고, 저장하면 stale 본문이 새 리비전으로 써져 롤백을 조용히 되돌린다. 서버 콘텐츠가 마지막 시드와 다르면 재시드하되, dirty draft(시드에서 벗어난 편집)는 덮지 않는다(guarded render-time setState, 패키지 에디터는 content_hash 스코프 캐시로 동일 효과).
- **레이아웃 상주 컴포넌트(셸/사이드바)가 여는 async 뮤테이션은 완료 시점의 위치를 확인하고 내비게이션할 것.** launcher promise가 layout에 상주하면 사용자가 그 사이 다른 화면으로 이동해도 살아남아, 뒤늦은 `router.push`가 편집 중 화면을 강제 unmount(미저장 상태 소실 + 컨텍스트 탈취)한다 — start 시점 `location.pathname+search`를 저장해 완료 시 동일할 때만 push한다. 진입점이 여럿인 뮤테이션은 각 버튼 disabled에 더해 **launch() 진입부의 중앙 `isPending` 가드**로 이중 제출을 닫는다(버튼 하나가 가드를 빠뜨려도 방어).
- **jsdiff로 콘텐츠 diff를 만들 땐 `stripTrailingCr`+`ignoreNewlineAtEof`를 켜고, 렌더는 useMemo+라인 상한으로 감쌀 것.** 옵션 없이는 CRLF 스냅샷(Windows 작성 .skill)과 LF 리비전이 전 라인 변경으로, 말미 개행 차이가 유령 -x/+x 쌍으로 오표기된다. diff 계산은 렌더 바디에서 부모 리렌더마다 재실행되므로 useMemo로 고정하고, 파일당 표시 상한(예: 2MB)까지 입력이 허용되면 라인 수 상한(예: 5000) 초과 시 placeholder+소스 뷰어 유도로 메인 스레드 블로킹을 막는다.
- **행 클릭(onRowClick) 표 + 셀 인터랙티브 요소 조합의 3규칙.** ① 셀 안 위젯 클릭은 DataTable이 행 내비게이션으로 승격하지 않게 가드한다 — 새 셀 위젯 타입을 추가하면 `data-table.tsx`의 closest 셀렉터에 포함됐는지 확인(행 체크박스 클릭이 소스 탭으로 이탈한 실사례; 헤더 전체선택만 쓰던 mock E2E는 이 클래스를 못 잡는다 — 행 단위 체크 회귀 테스트 필수). ② 벌크/확인 다이얼로그는 선택 시점 **객체 스냅샷이 아니라 id를 저장**하고 실행·표시 시점의 현재 목록에서 파생한다(선택 통지는 id 시그니처 가드로 수렴하므로 같은 선택+refetch면 재통지되지 않는다 — 스냅샷은 stale). ③ 같은 뮤테이션의 진입점이 여럿이면 pending 가드까지 포함해 공유 훅으로 단일화한다(빌더 launcher — 목록 행만 가드가 빠져 이중 세션 생성 가능했음).
- **구분자/시그니처용 제어 문자는 반드시 이스케이프 소스 표기(`'\u0000'`)로 쓸 것.** 리터럴 NUL을 소스에 넣으면(에디터/도구 경유로 조용히 들어감) **git이 파일을 바이너리로 취급**해 diff·리뷰·일부 린트 표면에서 코드가 통째로 사라진다 — 컴파일·테스트는 전부 그린이라 아무도 모른다(data-table 시그니처 join에서 실발생). 커밋 후 `git diff --stat`에 소스 파일이 `Bin`으로 보이면 즉시 제어 문자를 의심한다.
- **화면을 연 뒤에 서버에서 생기는 상태(승인 요청 등)를 한 번 가져온 목록에서 찾지 말 것.** 워크플로 실행 상세는 실행이 승인 대기에 닿기 전에 열리는데, 승인함 목록을 마운트 때 한 번만 읽어 새로고침 전까지 승인 카드가 안 보였다(W4b E2E에서 발견, 스크린샷은 새로고침 뒤라 가려짐). 기다리는 지점(상태+노드)마다 쿼리 키를 새로 만들고, 찾을 때까지만 폴링한다(`useWorkflowRunApproval`).
- **E2E에서 "메시지가 전송/렌더됐다"를 page-wide `getByText`로 단언하지 말 것** — emptyContent/힌트 패널이 같은 텍스트를 echo하는 화면(빌더의 `user_request` 등)에선 발화가 없어도 통과하는 토톨로지가 된다. `[data-moldy-message-id]` 버블 locator + `.filter({ hasText })`로 스코프하고, 중복 검사도 버블 count로 단언한다(Phase 1.5 리뷰).

### CI·게이트

- **체커를 CI/pre-commit 게이트로 연결하기 전에 "위반이 있을 때 실제로 exit 1이 나는지"를 확인할 것.** exit 0 그린에는 두 가지 함정이 있다: ① 파이프라인(`cmd | tail`)이 exit 코드를 삼키는 착시(pyright 968 백로그 오판의 원인 — `cmd >/dev/null 2>&1; echo $?`로 확인), ② 체커의 **기본 모드가 보고-전용**이라 애초에 실패할 수 없는 경우(`check-frontend-architecture.mjs` 비-strict는 위반 48건에도 항상 exit 0, 강제는 `--strict`뿐 — PR #287 2차 리뷰에서 발견). 게이트 후보는 위반을 주입해 빨간불이 실제로 켜지는지 본 뒤 연결하고, 가드에 예외를 등록하면 예외의 **네거티브 회귀 테스트**(차단돼야 할 케이스가 여전히 차단되는지)를 함께 커밋한다(`tests/unit/lint/guard-exemptions.test.ts` 패턴 — 가드가 tests/도 스캔하므로 억제 디렉티브 픽스처는 동적 조립로 자기-검출 회피).
- **inline `# noqa`는 커밋 훅의 포매터가 무효화할 수 있다.** lint-staged가 `ruff check --fix` **이후에** `ruff format`을 돌리므로, 포매터가 한 줄 호출을 여러 줄로 재배치하면 noqa 주석이 diagnostic anchor 라인에서 떨어져 나가 커밋된 코드가 다시 레드가 된다(PR #288에서 S607 2건 재발). noqa는 diagnostic이 걸리는 라인(예: subprocess 인자 리스트 줄)에 붙이고, **커밋 직후 `ruff check`를 재실행**해 훅의 재포맷이 억제를 깨지 않았는지 확인한다.
- **위임(delegation) 관계인 두 API의 등가성 테스트를 출력 상호 비교(`f(x) == g(x)`)로 쓰지 말 것.** 한쪽이 다른 쪽에 위임하는 구조에서는 X==X tautology가 되어 mutation에도 green을 유지한다 — BE-P5 리뷰에서 persist의 memory 마스킹을 제거한 mutation이 등가성 테스트를 통과했다(PR #294 2차 리뷰). 명시적 기대값(독립 오라클)으로 양쪽을 각각 고정해, 위임이 풀리거나 한쪽이 재구현돼도 계약 이탈이 잡히게 한다.
- **create/update가 공유하는 정합성 검증은 update 전용 위반 테스트(정상 리소스를 비정합 상태로 PATCH)로 별도 잠글 것.** create 422 테스트만으로는 update 분기가 무방비다 — Stage 2 적대 리뷰 mutation 실증에서 `mcp_service.update_server`의 `validate_payload_consistency`를 제거해도 48개 테스트가 그린이었다(유일한 PATCH 테스트가 이미 정합인 필드만 패치해 검증이 no-op). 감사(audit) 이벤트도 같은 함정: **실행되는 것과 단언되는 것은 다르다** — action/outcome/reason_code/metadata를 단언하는 테스트가 없으면 outcome 반전 mutation이 조용히 통과한다(probe/import에서 실증). 신규 감사 액션은 `tests/test_audit_integration.py`에 내용 단언을 함께 추가한다.
- **커버리지 갭을 메우는 회귀 테스트는 커밋 전에 잡으려는 mutation을 주입해 FAIL을 실증할 것 — 특히 정렬·순서 계약.** 픽스처 생성 순서가 기본 정렬과 우연히 일치하면 거짓 자물쇠가 된다: export 이름순 테스트가 `add_all([zeta, alpha])`로 시드해 기본 정렬(created_at desc)도 [alpha, zeta]를 내놓아 order_by_name 무시 mutation이 그린 통과했다(Stage 2 fresh-eyes 리뷰 실증). 대조 정렬과 결과가 갈리도록 시드 순서를 설계하고, 같은 테스트 안 연속 요청의 행 식별은 created_at 정렬(타임스탬프 tie 비결정) 대신 outcome 등 판별 컬럼으로 한다.

---

## ADR 인덱스

| ID | 제목 | 핵심 |
|----|------|------|
| ADR-001 | Deep Agent Engine | `create_deep_agent` 단일화, MCP는 `MultiServerMCPClient` |
| ADR-002 | Checkpointer | LangGraph `AsyncPostgresSaver` |
| ADR-003 | Skills Memory | skill 시스템 + memory 설계 |
| ADR-004 | M4 Cleanup | 마이그레이션 정리 |
| ADR-005 | Builder Assistant | 대화형 에이전트 생성 메타 에이전트 |
| ADR-006 | Assistant UI Runtime | UI 실행 정책 |
| ADR-007 | Credentials field_keys Cache | list API N+1 복호화 회피 |
| ADR-008 | Connection Entity | MCP/credential 연결 모델 |
| ADR-009 | Greenfield Credentials | Cipher V2, multi-key rotation |
| ADR-010 | UI Tokens / Dialog Shell | 디자인 토큰 |
| ADR-011 | SSE Stream Resume | 스트리밍 재개 |
| ADR-012 | HiTL Middleware Migration | deepagents 자동 주입 회피, 명시 인스턴스 추가 |
| ADR-013 | Service LLM Key from Credentials | ENV > system > user 우선순위 |
| ADR-014 | Chat Model Factory Strategy | GPT-5 / Anthropic quirk 분리 |
| ADR-016 | Multi-user Auth | JWT + HttpOnly + refresh rotation + super_user |
| ADR-017 | Marketplace Resources | Skill/MCP/Agent 공유 레이어, Phase 1 Skill |
| ADR-018 | Relative Storage Path | worktree 간 data 경로 안정화 |
| ADR-019 | System LLM Settings | 역할별 모델 선택 + base_url 주입 |
| ADR-025 | Memory Tiers and Run Paths | 실행 경로별 기억 읽기·쓰기, 프로필·자동 회상·검색 3계층, 문장을 새로 쓰지 않는 정리 |
| ADR-026 | Workflow Execution | 버전 고정(지문) 정의, job worker의 단계 행 실행, 업무 승인·단계 안 도구 승인·결과 불명 확인의 한 승인함, 실행 중 단계는 다시 실행하지 않음 |

각 ADR 본문은 `docs/design-docs/`에 있다.

---

## 현재 상태 요약

- **백엔드**: M69까지 마이그레이션 적용. 멀티유저 인증, marketplace skill publish/install, System LLM settings, schedule productization, Agent API, memory controls, audit events, generated artifacts, credential OAuth states, conversation runs, agent blueprints, chat navigator indexes, subagent runtime, executor split 반영.
- **프론트엔드**: 멀티유저 로그인/회원가입 UI, MCP 서버 관리, Skill/Credential/Marketplace 관리, 채팅 SSE 스트리밍, artifact preview/right rail/library, memory/settings, Agent API settings, 트리거 스케줄링, Builder 마법사.
- **다음 단계**: MCP/Agent marketplace 확장, artifact/share E2E 강화, long-running scheduler/worktree 운영 안정화.
- 자세한 태스크 현황은 `docs/TASKS.md` 참조
- 기능 명세는 `docs/PRD.md` + `docs/PRD-screens.md` 참조
