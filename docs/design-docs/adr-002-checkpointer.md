# ADR-002: Checkpointer 기반 대화 관리

## 상태: 승인됨

## 맥락

현재 Moldy의 대화 메시지는 `messages` 테이블에 저장된다. 매 요청마다:
1. 사용자 메시지를 DB에 저장 (`save_message`)
2. 전체 히스토리를 DB에서 조회 (`list_messages`)
3. LangChain 메시지로 변환하여 에이전트에 전달
4. 에이전트 응답을 다시 DB에 저장 (`save_message`)

이 방식의 문제점:
- **이중 관리**: DB와 에이전트 내부 상태가 분리되어 불일치 가능
- **매 요청 전체 히스토리 로딩**: N개 메시지를 매번 DB에서 읽고 변환
- **tool_calls 손실**: `save_message`가 assistant 응답의 `content`만 저장하여 tool call 히스토리 유실
- **LangGraph 기능 제한**: checkpointer 없이는 time-travel, state 복원 등 고급 기능 사용 불가

M1에서 `create_deep_agent`로 전환했으므로, LangGraph `AsyncPostgresSaver` checkpointer를 도입하여 대화 상태 관리를 프레임워크에 위임한다.

---

## 결정

### 1. AsyncPostgresSaver 초기화 패턴

#### 모듈 위치: `backend/app/agent_runtime/checkpointer.py` (신규)

모듈-레벨 싱글턴으로 관리. `main.py` lifespan에서 초기화/정리.

스트림 기록과 읽기 폴링은 같은 psycopg 풀을 쓴다. 느린 실행이 겹칠 때 다른 대화까지 연결을 기다렸으므로, 현재 기본값은 시작 시 2개, 최대 20개 연결이다.

```python
# backend/app/agent_runtime/checkpointer.py

from __future__ import annotations

import logging
from psycopg_pool import AsyncConnectionPool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

logger = logging.getLogger(__name__)

_pool: AsyncConnectionPool | None = None
_checkpointer: AsyncPostgresSaver | None = None


async def init_checkpointer(conn_string: str) -> None:
    """앱 시작 시 checkpointer 초기화. lifespan에서 호출."""
    global _pool, _checkpointer
    _pool = AsyncConnectionPool(conninfo=conn_string)
    await _pool.open()
    _checkpointer = AsyncPostgresSaver(conn=_pool)
    await _checkpointer.setup()  # checkpoint 테이블 자동 생성
    logger.info("Checkpointer initialized (PostgreSQL)")


async def shutdown_checkpointer() -> None:
    """앱 종료 시 connection pool 정리. lifespan에서 호출."""
    global _pool, _checkpointer
    if _pool:
        await _pool.close()
    _pool = None
    _checkpointer = None
    logger.info("Checkpointer shut down")


def get_checkpointer() -> AsyncPostgresSaver:
    """checkpointer 싱글턴 반환. 초기화 전 호출 시 RuntimeError."""
    if _checkpointer is None:
        raise RuntimeError("Checkpointer not initialized. Call init_checkpointer() first.")
    return _checkpointer
```

#### 왜 싱글턴인가

- `executor.py`와 `trigger_executor.py` 모두 checkpointer에 접근 필요
- `trigger_executor.py`는 APScheduler 컨텍스트에서 실행되어 `request.app.state` 접근 불가
- 모듈-레벨 싱글턴이 가장 단순하고 모든 호출자에게 동일한 접근 방식 제공

#### lifespan 통합 (main.py)

```python
from app.agent_runtime.checkpointer import init_checkpointer, shutdown_checkpointer

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # ... 기존 시드 로직 ...

    # Checkpointer 초기화 — database_url에서 asyncpg 드라이버 접두사 제거
    checkpointer_url = settings.database_url.replace("+asyncpg", "")
    await init_checkpointer(checkpointer_url)

    # ... 기존 스케줄러 로직 ...
    yield
    # Shutdown
    scheduler.shutdown(wait=False)
    await shutdown_checkpointer()
```

#### Connection string 변환

| 용도 | 형식 | 예시 |
|------|------|------|
| SQLAlchemy async | `postgresql+asyncpg://` | `settings.database_url` |
| Alembic sync | `postgresql://` | `settings.database_url_sync` |
| **psycopg v3 (checkpointer)** | `postgresql://` | `settings.database_url.replace("+asyncpg", "")` |

`database_url`에서 `+asyncpg`를 제거하여 파생. 별도 설정 변수를 추가하지 않는다 (DRY).

#### 의존성 추가

```bash
uv add langgraph-checkpoint-postgres
# → psycopg[pool] 포함 (psycopg_pool 자동 설치)
```

#### executor.py 연결

```python
# executor.py — build_agent() 호출 시 checkpointer 전달
from app.agent_runtime.checkpointer import get_checkpointer

agent = build_agent(
    model,
    langchain_tools,
    system_prompt,
    middleware=middleware or None,
    checkpointer=get_checkpointer(),  # NEW
    name=f"agent_{thread_id[:8]}",
)
```

`build_agent()`은 이미 `checkpointer` 파라미터를 지원 (M1에서 추가됨, executor.py:34).

---

### 2. 메시지 변환 로직

#### 핵심 흐름 변경

**Before (M1):**
```
POST /messages
  1. save_message(user)          → DB INSERT
  2. list_messages()             → DB SELECT (전체 히스토리)
  3. convert_to_langchain_messages(full_history)
  4. agent.astream({messages: full_history})
  5. save_message(assistant)     → DB INSERT
```

**After (M2):**
```
POST /messages
  1. maybe_set_auto_title()      → DB UPDATE (조건부)
  2. agent.astream({messages: [new_user_msg]})
     → checkpointer auto-loads 이전 히스토리
     → checkpointer auto-saves 새 상태 (user + assistant)
  (save_message 호출 없음)
```

**핵심**: checkpointer가 있으면 `messages_history`에 전체 히스토리가 아닌 **새 메시지만** 전달. checkpointer가 이전 상태를 자동 복원하고, 새 상태를 자동 저장한다.

#### 메시지 조회: GET /conversations/{id}/messages

checkpointer에서 state를 직접 읽어 `MessageResponse` 형식으로 변환.

```python
# message_utils.py — 신규 함수 추가

from langchain_core.messages import (
    AIMessage, HumanMessage, ToolMessage, BaseMessage
)

_TYPE_TO_ROLE = {"human": "user", "ai": "assistant", "tool": "tool"}


def langchain_messages_to_response(
    messages: list[BaseMessage],
    conversation_id: uuid.UUID,
    base_timestamp: datetime | None = None,
) -> list[MessageResponse]:
    """LangChain BaseMessage 리스트를 MessageResponse 리스트로 변환.

    Args:
        messages: checkpointer에서 추출한 메시지 리스트
        conversation_id: 대화 ID
        base_timestamp: 기준 타임스탬프 (없으면 conversation.created_at 사용)
    """
    results = []
    base_ts = base_timestamp or datetime.utcnow()

    for idx, msg in enumerate(messages):
        role = _TYPE_TO_ROLE.get(msg.type, msg.type)
        content = msg.content if isinstance(msg.content, str) else str(msg.content)

        results.append(MessageResponse(
            id=uuid.UUID(msg.id) if msg.id else uuid.uuid4(),
            conversation_id=conversation_id,
            role=role,
            content=content,
            tool_calls=getattr(msg, "tool_calls", None) or None,
            tool_call_id=getattr(msg, "tool_call_id", None),
            created_at=base_ts + timedelta(milliseconds=idx),  # 합성 타임스탬프
        ))

    return results
```

#### 왜 `message_utils.py`인가

- 기존 `convert_to_langchain_messages()` (dict → BaseMessage)과 **대칭** 위치
- BaseMessage ↔ app format 변환이라는 동일 도메인
- 새 파일 생성 불필요

#### `created_at` 처리 전략

LangChain `BaseMessage`에는 타임스탬프가 없다. 선택지:

| 옵션 | 장점 | 단점 |
|------|------|------|
| A. nullable | 스키마 정직함 | 프론트엔드 수정 필요 |
| B. 합성 타임스탬프 | 프론트엔드 변경 없음 | 정확한 시간 아님 |
| C. checkpoint metadata | 정확함 | checkpoint당 1개 (메시지별 없음) |

**선택: B — 합성 타임스탬프**

`conversation.created_at`을 base로, 메시지 인덱스에 1ms씩 더한다. 프론트엔드는 순서만 보장되면 되고, 실제 시각은 참고용이다. 프론트엔드 코드 변경 제로.

#### checkpointer에서 메시지 추출

```python
# conversations.py — GET /messages 엔드포인트

from app.agent_runtime.checkpointer import get_checkpointer
from app.agent_runtime.message_utils import langchain_messages_to_response

async def list_messages(conversation_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    conv = await chat_service.get_conversation(db, conversation_id)
    if not conv:
        raise NotFoundError(...)

    checkpointer = get_checkpointer()
    config = {"configurable": {"thread_id": str(conversation_id)}}
    checkpoint_tuple = await checkpointer.aget_tuple(config)

    if not checkpoint_tuple:
        return []  # 아직 메시지 없음

    messages = checkpoint_tuple.checkpoint.get("channel_values", {}).get("messages", [])
    return langchain_messages_to_response(messages, conversation_id, conv.created_at)
```

**`aget_tuple()` 반환 구조:**
```python
CheckpointTuple(
    config={"configurable": {"thread_id": "..."}},
    checkpoint={
        "channel_values": {"messages": [HumanMessage(...), AIMessage(...), ...]},
        "channel_versions": {...},
    },
    metadata={"created_at": "...", "step": N},
    parent_config=...,
)
```

`channel_values.messages`는 역직렬화된 `BaseMessage` 리스트. 별도 graph 컴파일 없이 경량 조회 가능.

---

### 3. auto-title 로직 이동

#### 현재 위치

`chat_service.save_message()` 내부 (라인 92-102). `save_message()` 삭제 시 함께 사라짐.

#### 새 위치: `chat_service.py` 독립 함수

```python
# chat_service.py — 신규 함수

async def maybe_set_auto_title(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    content: str,
) -> None:
    """첫 사용자 메시지일 때 대화 제목을 자동 설정.

    Conversation.title이 기본값('새 대화')인 경우에만 UPDATE 실행.
    이미 제목이 설정된 경우 no-op (WHERE 조건으로 보장).
    """
    title = content.strip().replace("\n", " ")
    if len(title) > 40:
        title = title[:37] + "..."
    await db.execute(
        update(Conversation)
        .where(Conversation.id == conversation_id, Conversation.title == "새 대화")
        .values(title=title)
    )
    await db.commit()
```

#### 호출 위치: `conversations.py` POST 엔드포인트

```python
# conversations.py — send_message()

async def send_message(...):
    conv = await chat_service.get_conversation(db, conversation_id)
    ...
    # auto-title (save_message에서 분리)
    await chat_service.maybe_set_auto_title(db, conversation_id, data.content)

    agent = await chat_service.get_agent_with_tools(db, conv.agent_id, user.id)
    ...
    # checkpointer가 메시지 저장 → save_message 호출 불필요
    async def generate():
        async for chunk in execute_agent_stream(
            ...,
            messages_history=[{"role": "user", "content": data.content}],  # 새 메시지만
            thread_id=str(conversation_id),
            ...
        ):
            yield chunk
        # save_message(assistant) 호출 제거 — checkpointer가 자동 저장

    return StreamingResponse(generate(), ...)
```

#### 왜 router에서 호출하는가

- auto-title은 UI 메타데이터 업데이트 — 비즈니스 로직보다 프레젠테이션
- `execute_agent_stream()`의 관심사가 아님 (에이전트 실행에 무관)
- router가 request context를 가지고 있으므로 자연스러운 위치

#### trigger_executor.py 동시 수정 (S4 scope)

`trigger_executor.py`도 `save_message()`를 2곳에서 호출한다 (L43, L84). M4 scope이지만 `save_message()` 제거 시 컴파일 에러가 발생하므로 **S4에서 동시 수정 필수**.

```python
# trigger_executor.py — 현재 (변경 전)
await chat_service.save_message(db, conv.id, "user", trigger.input_message)   # L43
...
await chat_service.save_message(db, conv.id, "assistant", full_content)       # L84
```

```python
# trigger_executor.py — 변경 후
# L43: save_message 삭제 — checkpointer가 user 메시지 자동 저장
# L84: save_message 삭제 — checkpointer가 assistant 메시지 자동 저장
# auto-title 불필요: trigger는 이미 title=f"자동 실행: {now_str}"로 생성 (L40)
```

**핵심**: trigger_executor는 `title="자동 실행: ..."` 으로 대화를 생성하므로 `maybe_set_auto_title()` 호출이 필요 없음 (WHERE 조건 `title == "새 대화"`에 해당하지 않음).

`messages_history`는 이미 `[{"role": "user", "content": trigger.input_message}]` (L50)로 새 메시지만 전달하고 있어 변경 불필요.

---

### 4. 대화 삭제 시 checkpointer 정리

#### 정리 대상 테이블 (LangGraph 자동 생성)

| 테이블 | 내용 |
|--------|------|
| `checkpoints` | 체크포인트 상태 스냅샷 |
| `checkpoint_blobs` | 직렬화된 channel 데이터 |
| `checkpoint_writes` | 보류 중인 쓰기 |

모두 `thread_id` 컬럼으로 thread를 식별한다.

#### 유틸리티 함수: `checkpointer.py`

```python
# checkpointer.py — 추가 함수

async def delete_thread(thread_id: str) -> None:
    """thread의 모든 checkpoint 데이터를 삭제."""
    if _pool is None:
        return
    async with _pool.connection() as conn:
        await conn.execute(
            "DELETE FROM checkpoint_writes WHERE thread_id = %s", (thread_id,)
        )
        await conn.execute(
            "DELETE FROM checkpoint_blobs WHERE thread_id = %s", (thread_id,)
        )
        await conn.execute(
            "DELETE FROM checkpoints WHERE thread_id = %s", (thread_id,)
        )
```

#### 호출 위치: `conversations.py` DELETE 엔드포인트

```python
# conversations.py — delete_conversation()

from app.agent_runtime.checkpointer import delete_thread

async def delete_conversation(...):
    conv = await chat_service.get_conversation(db, conversation_id)
    ...
    await delete_thread(str(conversation_id))        # checkpoint 정리
    await chat_service.delete_conversation(db, conv)  # conversations 테이블 삭제
```

**순서 중요**: checkpoint 먼저 삭제 → conversations 테이블 삭제. conversations 삭제가 실패해도 orphan checkpoint가 남지 않음.

---

### 체크포인트 이력을 읽는 순서

PostgreSQL 세이버의 초기화 잠금에는 전용 연결을 쓴다. 잠금 대기 중에는 트랜잭션을 닫아 연결이 하나인 풀에서도 인덱스 준비가 진행되게 한다. 이력을 읽을 때도 세이버 반복자를 끝까지 소비한 뒤 조상을 조회한다. 반복자가 잡고 있는 연결을 같은 읽기 작업이 다시 기다리는 일을 막기 위해서다. [세이버 초기화](../../backend/app/agent_runtime/checkpointer.py) · [체크포인트 근거 조회](../../backend/app/services/conversation_history_evidence.py)

재개 입력은 선택한 계보의 커밋된 루트 체크포인트와 메시지·파일시스템 채널의 델타에서 구성한다. 그래프의 리듀서를 적용해야 편집으로 교체된 메시지나 압축으로 사라진 내용이 되살아나지 않는다. 보류된 태스크 쓰기나 근거 없는 채널 버전 변경은 과거 대화의 증거로 쓰지 않는다. 보존된 매니페스트의 바이트와 검증값은 유지하고, 공개할 때만 그래프 시작 채널에 남은 미커밋 입력을 제외한다. [메시지 복원](../../backend/app/agent_runtime/checkpoint_messages.py) · [준비 입력](../../backend/app/agent_runtime/prepared_run_input_builder.py) · [보존 이력 공개](../../backend/app/services/conversation_history_content.py)

### 편집·재생성과 분기 선택

대화에 사용자가 선택한 체크포인트를 저장한다. 편집은 고칠 메시지가 추가되기 직전 상태에서 시작하고 첫 메시지는 빈 루트에서 시작한다. 재생성은 선택한 상태에 새 사용자 메시지를 추가하지 않는다. 실행기는 일반 입력, 명시적 덮어쓰기, 재개 명령을 구별해 호출자가 지정한 분기 동작을 보존한다. 화면에는 형제 분기가 있을 때만 선택한 분기의 0부터 시작하는 순번과 전체 개수를 보낸다. [분기 생성](../../backend/app/services/thread_branch_service.py) · [실행 입력](../../backend/app/agent_runtime/agent_stream_execution.py) · [분기 표시](../../backend/app/routers/conversation_agent_protocol_state_snapshot.py)

체크포인터 쓰기는 ORM 롤백으로 취소할 수 없어 그래프 상태를 바꾸기 전에 분기 수정 가능 여부를 확인한다. 요약을 고정할 때는 대화 행을 잠그고, 체크포인트 없이 남은 부분 출력은 선택한 분기와 연결된 경우에만 표시한다. 후속 지시의 연결점을 찾을 때는 체크포인트를 페이지별로 읽어 메시지 전문 없이 후손을 추적한다. 실행 전에 종료된 경우에는 수락 당시 분기 또는 빈 스레드를 확인한다. [상태 변경](../../backend/app/routers/conversation_agent_protocol_state.py) · [요약 고정](../../backend/app/routers/conversation_pinned_summaries.py) · [후속 분기 결정](../../backend/app/services/conversation_run_steer_branch.py)

### 실행 소유권과 체크포인트 쓰기

세이버는 SDK가 그래프 식별자만 보내는 후속 쓰기에도 검증한 회사와 실행을 기록한다. 준비 실행에서는 동기 내구성을 사용하고 같은 리스에서 생성한 세이버 복제본만 진행 중인 저장을 공유한다. 태스크 쓰기가 먼저 도착하면 대응하는 체크포인트의 커밋을 기다린다. 같은 대화의 다른 리스나 저장이 거절된 선행 상태는 쓰기 근거가 될 수 없다. [준비 실행 구체화](../../backend/app/agent_runtime/prepared_run_materializer.py) · [리스 계보 검증](../../backend/tests/authz/test_lease_checkpoint_lineage.py)

보호 대상 채널과 별도 태스크 쓰기의 범위는 실제로 컴파일된 그래프에서 구한다. 정책이 바뀌면 선행 스냅샷을 새 정책으로 확인하고 근거가 끊긴 후속 쓰기를 거절한다. 인수 가능한 채팅의 PostgreSQL 세이버는 소유권 확인과 체크포인트 변경을 한 트랜잭션에 묶는다. 이력을 순회할 때는 항목 사이에 잠금을 풀어 다음 읽기부터 새 소유자를 반영한다. [정책 검증](../../backend/app/conversation_gate/checkpoint.py) · [복구 세이버](../../backend/app/agent_runtime/recovery_checkpoint_saver.py)

### 재개 시 입력 소비와 외부 효과 확인

클라이언트 메시지 ID는 보존하고 서버가 확인한 실행 연결은 별도로 기록한다. 복구 시 입력 영수증의 순서와 실제 그래프 이력을 대조한다. 기존 ID의 메시지 교체, 스테이징된 지시, 나중에 나온 답변만으로 새 지시가 모델에 도달했다고 볼 수 없기 때문이다. 전달 확인에는 실제 모델 호출에 쓰인 원문과 일치하는 커밋된 근거가 필요하다. 이력이 압축됐다는 이유만으로 지시를 재전송하지 않는다. [입력 영수증](../../backend/app/agent_runtime/run_recovery_checkpoint.py) · [모델 전달 확인](../../backend/app/agent_runtime/chat_steer_model_delivery.py)

미결 인터럽트는 실행이 고정한 계보와 태스크의 종료 상태에서 찾는다. 동일 스레드의 다른 분기나 답변이 끝난 예전 인터럽트로 재개하지 않는다. 복구 시 체크포인트 델타를 적용한 뒤 밖에 보인 도구 이벤트와 대조한다. 보류된 요청은 결과를 입증하지 않으므로 소유자를 잃은 외부 쓰기의 재시도는 사람이 확인한다. [미결 입력](../../backend/app/agent_runtime/langgraph_pending_inputs.py) · [도구 결과 복구](../../backend/app/services/conversation_run_recovery_checkpoint.py)

### 압축 이력과 아카이브의 범위

컴파일된 그래프는 동시에 여러 모델 호출에 쓰일 수 있어 압축 중인 아카이브 상태는 호출마다 분리한다. 롤백 이력은 SDK 이력과 파일명 공간을 나누고, 과거 이력 가져오기와 롤백은 가능한 두 저장 주체에 걸쳐 직렬화해 같은 가상 파일이 둘 생기지 않게 한다. [압축 상태](../../backend/app/agent_runtime/archive_summarization.py) · [이력 저장소](../../backend/app/agent_runtime/offload_storage_backends.py)

룸에서는 압축으로 빠진 메시지와 미디어를 아카이브하지 않을 수 있다. 이때 복구 파일을 안내하거나 저장 오류를 남기지 않는다. 보존된 대화의 스냅샷은 선택한 소수의 구체화된 이력에서 읽어 비활성 분기와 원시 트레이스까지 불러오거나 공개하는 일을 막는다. [룸 압축](../../backend/app/agent_runtime/private_chat_summarization.py) · [보존 스냅샷](../../backend/app/services/ag_ui_snapshot_retained.py)

### 메시지 식별자와 첨부 연결

메시지 본문과 식별자는 그래프가 보관한다. 피드백과 첨부는 별도 메시지 테이블의 외래 키 없이 이 식별자로 연결하고, 메시지에 처음 부여한 시각은 저장해 이후 조회에서도 고정한다. 전송 전 첨부는 연결을 비워 두고, 전송 후 활성 분기에서 조회 경로와 같은 규칙으로 마지막 사용자 메시지의 ID를 구한다. 이 방식은 원래 ID가 없던 메시지도 같은 말풍선에 연결한다. [대화 모델](../../backend/app/models/conversation.py) · [첨부 연결](../../backend/app/services/chat/attachments.py)

체크포인트에는 첨부 참조를 남긴다. 실제 파일은 모델 호출 시 해석하고, 현재 모델이 이미지 입력을 지원할 때만 이미지를 보내므로 모델 교체 후에도 기존 대화를 이어갈 수 있다. [모델 입력 구성](../../backend/app/agent_runtime/attachment_inputs.py)

## execute_agent_stream() 시그니처 변경

### 파라미터 의미 변경 (시그니처 유지)

```python
async def execute_agent_stream(
    provider: str,
    model_name: str,
    api_key: str | None,
    base_url: str | None,
    system_prompt: str,
    tools_config: list[dict[str, Any]],
    messages_history: list[dict[str, str]],  # 의미 변경: 전체 히스토리 → 새 메시지만
    thread_id: str,
    model_params: dict[str, Any] | None = None,
    middleware_configs: list[dict[str, Any]] | None = None,
) -> AsyncGenerator[str, None]:
```

**변경 사항:**
- `messages_history`: 전체 대화 히스토리 → **새 사용자 메시지만** (1개 dict)
- checkpointer가 이전 히스토리를 자동 복원
- `trigger_executor.py`도 동일 패턴 적용 (새 메시지만 전달)

내부 변경:
```python
# executor.py 내부

agent = build_agent(
    model,
    langchain_tools,
    system_prompt,
    middleware=middleware or None,
    checkpointer=get_checkpointer(),  # NEW
    name=f"agent_{thread_id[:8]}",
)
```

외부 호출자(`conversations.py`, `trigger_executor.py`) 시그니처 변경 없음.

---

## DB 마이그레이션 계획

### token_usages FK 변경

```sql
-- Before
ALTER TABLE token_usages DROP CONSTRAINT fk_token_usages_message_id;
ALTER TABLE token_usages DROP COLUMN message_id;

-- After
ALTER TABLE token_usages ADD COLUMN conversation_id UUID REFERENCES conversations(id);
```

### messages 테이블 제거

```sql
DROP TABLE messages;
```

### Alembic 마이그레이션 순서

1. `token_usages`에 `conversation_id` 컬럼 추가 (nullable)
2. 기존 데이터 마이그레이션: `message_id` → `conversation_id` (JOIN으로 채움)
3. `token_usages.message_id` 컬럼 제거
4. `messages` 테이블 DROP
5. `token_usages.conversation_id`를 NOT NULL로 변경

> **참고**: PoC 단계이므로 기존 데이터 마이그레이션은 선택적. `alembic downgrade`는 messages 테이블을 재생성하되 데이터는 복원하지 않음.

---

## 대안

### 옵션 A: Checkpointer 전면 전환 (선택)

- **장점**: 메시지 이중 관리 제거, LangGraph 기능(time-travel, state 복원) 활용, 코드 단순화
- **단점**: checkpoint 내부 구조 의존, `created_at` 합성 필요

### 옵션 B: Checkpointer + Messages 테이블 병행 (기각)

- **장점**: 기존 API 변경 최소화, 정확한 타임스탬프 유지
- **단점**: 이중 관리 문제 해결 안 됨, 불일치 리스크, 코드 복잡도 증가

### 옵션 C: Messages 테이블 유지 + Checkpointer 없음 (기각)

- **장점**: 변경 없음
- **단점**: tool_calls 손실 문제 미해결, LangGraph 고급 기능 사용 불가, 매 요청 전체 히스토리 로딩

---

## 변경 파일 요약

| 파일 | 변경 유형 | 상세 |
|------|-----------|------|
| `agent_runtime/checkpointer.py` | **신규** | AsyncPostgresSaver 싱글턴 + init/shutdown + delete_thread |
| `main.py` | **수정** | lifespan에서 checkpointer 초기화/정리 |
| `executor.py` | **수정** | build_agent()에 `checkpointer=get_checkpointer()` 전달 |
| `routers/conversations.py` | **수정** | GET/messages → checkpointer 조회, POST/messages → save_message 제거, DELETE → delete_thread |
| `services/chat_service.py` | **수정** | `save_message()` 삭제, `list_messages()` 삭제, `maybe_set_auto_title()` 신규, `save_token_usage()` FK 변경 |
| `agent_runtime/message_utils.py` | **수정** | `langchain_messages_to_response()` 추가 |
| `agent_runtime/trigger_executor.py` | **수정** | `save_message()` 2곳 제거 (L43, L84). checkpointer 자동 저장으로 대체 |
| `models/conversation.py` | **수정** | `Message` 클래스 제거 |
| `models/token_usage.py` | **수정** | `message_id` → `conversation_id` FK |
| `schemas/conversation.py` | **수정** | `MessageResponse.created_at` 유지 (합성 타임스탬프) |
| `alembic/versions/` | **신규** | messages DROP + token_usages FK 변경 |
| `pyproject.toml` | **수정** | `langgraph-checkpoint-postgres` 추가 |

### 유지되는 모듈 (변경 없음)

| 파일 | 이유 |
|------|------|
| `streaming.py` | `astream()` 입출력 동일 — checkpointer는 agent 내부에서 동작 |
| `model_factory.py` | LLM 생성 무관 |
| `tool_factory.py` | 도구 생성 무관 |
| `middleware_registry.py` | 미들웨어 무관 |

---

## 결과

- **코드 제거**: `save_message()`, `list_messages()` 삭제. messages 모델/테이블 제거
- **단순화**: 메시지 저장/조회가 LangGraph 프레임워크에 위임됨
- **기능 확장**: time-travel, state 복원, conversation forking 가능 (향후)
- **성능**: 매 요청 전체 히스토리 DB 조회 제거 — checkpointer가 내부 최적화
- **리스크**: `aget_tuple()` 내부 구조 의존 — LangGraph 버전 업에 따라 변경 가능. 이를 `message_utils.py`의 변환 함수로 캡슐화하여 영향 범위 최소화
- **의존성**: `langgraph-checkpoint-postgres` + `psycopg[pool]` 추가

---

## 핵심 데이터 흐름 (M2 이후)

```
POST /api/conversations/{id}/messages
│
├─ 1. maybe_set_auto_title(content)                [chat_service → DB]
├─ 2. get_agent_with_tools(agent_id)               [chat_service → DB]
├─ 3. build_effective_prompt(agent)                 [chat_service]
├─ 4. build_tools_config(agent, conversation_id)    [chat_service]
│
├─ 5. execute_agent_stream(                         [executor.py]
│       ...,
│       messages_history=[{role: "user", content}],  ← 새 메시지만
│       thread_id=str(conversation_id),
│       ...)
│    │
│    ├─ 5a. create_chat_model()                     [model_factory]
│    ├─ 5b. create_*_tool() × N                     [tool_factory]
│    ├─ 5c. build_middleware_instances()             [middleware_registry]
│    ├─ 5d. build_agent(checkpointer=saver)         [executor → deep agent]
│    ├─ 5e. checkpointer auto-loads 이전 히스토리
│    └─ 5f. stream_agent_response()                 [streaming → SSE]
│           → checkpointer auto-saves 새 상태
│
└─ 6. StreamingResponse → Frontend (SSE)


GET /api/conversations/{id}/messages
│
├─ 1. checkpointer.aget_tuple(thread_id)            [checkpointer.py]
├─ 2. checkpoint.channel_values.messages             [list[BaseMessage]]
├─ 3. langchain_messages_to_response()               [message_utils.py]
└─ 4. → list[MessageResponse]


DELETE /api/conversations/{id}
│
├─ 1. delete_thread(thread_id)                       [checkpointer.py → SQL]
└─ 2. delete_conversation(conv)                      [chat_service → DB cascade]
```

## 스트리밍 시간 측정

동시 실행 수가 달라지면 공유 체크포인터 풀의 대기 시간도 달라진다. 스트리밍 성능을 재확인할 때는 Playwright의 `--workers=1`로 경합을 줄이고 첫 조각이 마지막 조각보다 일찍 화면에 나타나는지 확인한다. [스트리밍 성능 테스트](../../frontend/e2e/chat-stream-perf.spec.ts)
