# Moldy Backend

FastAPI + SQLAlchemy + LangChain/LangGraph로 동작하는 AI 에이전트 빌더 백엔드.

전체 프로젝트 개요/스택/세팅은 루트 [`README.md`](../README.md) /
[`README_KO.md`](../README_KO.md) 참조.

## 빠른 시작

```bash
# 의존성 설치
uv sync

# DB 마이그레이션
uv run alembic upgrade head

# 개발 서버 (http://localhost:8001/docs)
uv run uvicorn app.main:app --reload --reload-dir app --port 8001
```

worktree에서 frontend 포트를 바꿔 띄우면 backend CORS도 같은 origin으로 맞춰야
합니다. 예: frontend `3010`, backend `8010`.

```bash
CORS_ALLOWED_ORIGINS=http://localhost:3010,http://127.0.0.1:3010 \
  uv run uvicorn app.main:app --reload --reload-dir app --port 8010
```

## 주요 명령

```bash
uv run pytest                # aiosqlite 기반 단위 테스트 (Postgres 불필요)
uv run ruff check .          # 린트
uv run ruff format .         # 포맷
uv run alembic revision -m "..." --autogenerate  # 새 마이그레이션

# PostgreSQL 통합 테스트는 일회용 DB를 띄우는 runner로 실행한다.
bash ../scripts/run-isolated-postgres-tests.sh paths tests/integration/test_name.py
```

`paths` 뒤에는 파일이나 `"파일::테스트[인자]"`를 여러 개 적을 수 있다. runner는 그 가운데
`integration` 마커가 붙은 테스트만 새 DB에서 돌리고, 끝나면 컨테이너를 지운 뒤 결과를 CI와
같은 방식으로 검사한다. 전체를 돌리는 방법은 루트 [`README_KO.md`](../README_KO.md#테스트)를
참조한다.

## 디렉토리 구조

`app/main.py`가 FastAPI 앱 팩토리. `routers/`(HTTP) → `services/`(비즈니스) →
`models/`(SQLAlchemy ORM) 3계층 구조. AI 실행은 `agent_runtime/` 격리.
런타임 경계와 실행 흐름은 [아키텍처 문서](../docs/ARCHITECTURE.md)를 참고한다.
