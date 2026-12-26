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

## 실제 실행 평가의 규칙 채점기

스킬 실행에 쓰는 OpenSandbox와 별도로 규칙 채점기가 필요합니다. 채점기는
[SkillEvaluator 1.5.0 배포본](https://pypi.org/project/skillevaluator/1.5.0/#files)의
[고정 파일](vendor/skillevaluator-1.5.0/SHA256SUMS)만 읽습니다. 전체 패키지를
설치하거나 채점기에 모델 키를 설정할 필요가 없습니다.

- Linux에서 소스로 실행한다면 Python 3.12와 `libseccomp.so.2`가 필요합니다.
  Ubuntu·Debian에서는 `sudo apt install libseccomp2`로 설치합니다.
  백엔드 Docker 이미지에는 이 라이브러리가 포함됩니다.
- macOS에서는 Docker를 실행하고 아래의 고정 이미지를 한 번 받아 두세요.
  실행 가능 여부를 조회할 때는 로컬 Docker 소켓(`/var/run/docker.sock`)으로
  이미지가 있는지만 확인합니다. 채점 중에는 이미지를 내려받지 않습니다.
  Python 실행 환경만 읽기 전용
  컨테이너에 격리하고, 외부 네트워크와 앱의 데이터 폴더는 연결하지 않습니다.

```bash
docker pull python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
```

`grader_unavailable`이 표시되면 백엔드와 워커 양쪽의 위 조건을 확인하세요.
`backend/`에서 다음 명령으로 먼저 배포 파일 목록과 체크섬을 확인한 뒤
실제 격리 환경에서 가상 입력을 채점할 수 있는지 확인합니다.

```bash
uv run --frozen python -I -S -B app/skills/intake/grader_child.py verify
uv run --frozen python -c 'import asyncio; from app.skills.intake.rule_grader import grader_available; print(asyncio.run(grader_available()))'
```

첫 명령이 실패하면 원본 파일을 복원하세요. 두 번째 명령이 `True`를 출력한 뒤
새 견적을 받을 수 있습니다. 규칙 채점기가 중단돼도 기존 답변 평가는 계속
사용할 수 있습니다. 진행 중 채점에 실패한 시행은 미측정으로 남으며
이미 결제한 호출을 다시 보내지 않습니다.
