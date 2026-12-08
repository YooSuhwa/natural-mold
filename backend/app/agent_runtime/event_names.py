"""Centralized SSE event name constants.

W3-out 트랙 도중 발견 — ``streaming.py`` 가 emit 하는 이벤트 이름과
``routers/conversations.py`` 의 검증 로직 (``_is_pending_interrupt`` /
``_replay_resume_generator``) 이 별개의 매직 스트링으로 정의되어 있어
한 쪽이 rename 되면 silent breakage 가 발생할 수 있다 (예: ``"interrupt"``
→ ``"hitl_pause"`` 변경 시 resume endpoint 의 409 차단이 silently no-op).

이 모듈은 단일 source of truth — emit 측과 검증 측이 모두 import 한다.
새 SSE 이벤트 추가 시 여기에 상수 등록.
"""

from __future__ import annotations

from typing import Final

MESSAGE_START: Final = "message_start"
CONTENT_DELTA: Final = "content_delta"
MESSAGE_END: Final = "message_end"
ERROR: Final = "error"
INTERRUPT: Final = "interrupt"
TOOL_CALL_START: Final = "tool_call_start"
TOOL_CALL_RESULT: Final = "tool_call_result"
FILE_EVENT: Final = "file_event"
COMPACTION: Final = "moldy.compaction"
RUN_STEER: Final = "moldy.run_steer"
UI_DATA_EVENT: Final = "moldy.ui_data"
SUBAGENT_NAMES: Final = "moldy.subagent_names"
MEMORY_RECALLED: Final = "moldy.memory_recalled"
SKILL_DRAFT: Final = "moldy.skill_draft"
EXCLUDED_CAPABILITIES: Final = "moldy.excluded_capabilities"
SKILL_VALIDATION: Final = "moldy.skill_validation"
MEMORY_PROPOSED: Final = "memory_proposed"
MEMORY_SAVED: Final = "memory_saved"
MEMORY_REJECTED: Final = "memory_rejected"
MEMORY_DELETED: Final = "memory_deleted"
AGENT_MEMO_PROPOSED: Final = "agent_memo_proposed"

STALE: Final = "stale"
