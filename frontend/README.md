# Moldy Frontend

Next.js 16 + React 19 기반 Moldy 웹 클라이언트입니다. 전체 프로젝트 세팅은
루트 [`README.md`](../README.md) / [`README_KO.md`](../README_KO.md)를 먼저 참고하세요.

## 빠른 시작

```bash
bun install
cp .env.example .env.local
bun run dev --port 3000
```

Open [http://localhost:3000](http://localhost:3000) with your browser to see the result.

`NEXT_PUBLIC_API_BASE_URL`은 실제 backend 포트를 가리켜야 합니다. 기본값은
`http://localhost:8001`입니다.

## Worktree 포트/CORS

frontend 포트가 바뀌면 backend의 `CORS_ALLOWED_ORIGINS`도 같은 origin을 허용해야
합니다. 예: frontend `3010`, backend `8010`.

```bash
# backend
cd ../backend
CORS_ALLOWED_ORIGINS=http://localhost:3010,http://127.0.0.1:3010 \
  uv run uvicorn app.main:app --reload --reload-dir app --port 8010

# frontend
cd ../frontend
NEXT_PUBLIC_API_BASE_URL=http://localhost:8010 bun run dev --port 3010
```

Next.js가 포트 충돌로 자동 선택한 포트를 그대로 쓰면 CORS/cookie/CSRF가 어긋날 수
있으므로 `--port`로 고정하세요.

## 테스트

```bash
bun run lint
bun run tsc --noEmit
bun run test --run
bun run build
bun run test:e2e
```

## Playwright E2E 인증

E2E는 각 테스트가 로그인 폼을 반복해서 통과하지 않고, global setup에서 한 번 API
로그인 세션을 만들어 `storageState`로 주입하는 방식을 사용합니다.

`frontend/.env.example`의 테스트 계정 값을 필요하면 로컬/CI에서 덮어씁니다:

```env
E2E_USER_EMAIL=e2e@moldy.local
E2E_USER_PASSWORD=e2e-password-change-me
```

권장 흐름은 `login → register fallback → login → e2e/.auth/<lane>-user.json 저장`입니다.
scripted/live는 각각 `scripted-user.json`/`live-user.json`을 사용하며,
`E2E_AUTH_STATE_PATH`로 명시적으로 덮어쓸 수 있습니다. `e2e/.auth/`는 생성
산출물이므로 커밋하지 않습니다. `PW_SKIP_BACKEND=1`은
모든 `/api/*` 요청을 mock하는 spec에서만 사용하세요.

## Playwright E2E lanes

Todo04의 lane runner가 PostgreSQL 16, backend/frontend, live egress proxy(live만)를
포함한 disposable lifecycle을 소유합니다. 사용자가 DB를 만들거나 migration·서비스
종료를 수동으로 수행하지 않습니다. 각 실행은 scripted `3100/8101`, live `3200/8201`,
Playwright `workers=1`/`retries=0`, 기존 서버 재사용 금지로 고정되며 성공·실패·SIGINT
뒤 owned resource를 정리합니다.

```bash
# scripted smoke
bun run test:e2e:scripted --project=scripted-smoke

# scripted full (기본 scripted project)
bun run test:e2e:scripted --project=scripted-full

# scripted capture (capture tour를 요청할 때만)
E2E_CAPTURE_TOUR=1 bun run test:e2e:scripted --project=scripted-capture

# live manual: 셸에 LITELLM_BASE_URL과 LITELLM_API_KEY가 있으면 그대로 실행
bun run test:e2e:live

# live manual: 다른 주소나 모델을 지정할 때
E2E_LLM_BASE_URL='https://llm.example/v1' \
E2E_LLM_API_KEY='...' \
E2E_LLM_MODEL='claude-sonnet-5-5' \
bun run test:e2e:live
```

live lane은 `E2E_LLM_BASE_URL`과 `E2E_LLM_API_KEY`를 씁니다. 둘 다 비어 있으면
`LITELLM_BASE_URL`과 `LITELLM_API_KEY`를 한 쌍으로 씁니다. 주소와 키 가운데 하나만 있으면 키가
다른 주소로 가지 않도록 실행하지 않습니다. `E2E_LLM_MODEL`을 비우면 `claude-sonnet-5-5`를
쓰고, `backend/app/seed/e2e_llm_models.json`에 단가가 없는 모델이면 아무것도 띄우기 전에
멈춥니다. 한 번 실행할 때 모델을 250번까지 부르며 `E2E_LLM_MAX_CALLS`로 바꿀 수 있습니다.
끝나면 모델이 답한 횟수를 출력하고, 한도를 다 썼으면 따로 알립니다. 한도에는 취소하거나 실패한
호출도 들어갑니다.

`--list`를 붙인 live 실행은 실제 provider 호출 없이 고정된 열한 개의 live test만 선택하는지
확인할 때 사용합니다. 이때는 주소, 키, 모델을 지정하지 않아도 됩니다.
scripted lane은 runner가 E2E scripted model을 활성화하며, 외부 LiteLLM 값은 전달하지
않습니다.

runner manifest는 `E2E_RUN_MANIFEST`로 지정할 수 있고, 기본값은
`.omo/evidence/project-restart-consolidated-roadmap/e2e-<lane>-<pid>-<timestamp>.json`입니다.
`E2E_EXPORT_SLUG`로 export slug를 지정할 수 있습니다. 실행 종료 전
selection/execution receipt, JUnit/Playwright 결과와 capture를 secret scan한 뒤,
`export-manifest.json`과 allowlist에 맞는 파일을
`output/e2e-captures/<Asia-Seoul-date>-<E2E_EXPORT_SLUG>/`로 export합니다. Screenshot은
`scripted-capture`에서만 export되며, export 후 run root도 제거됩니다.
