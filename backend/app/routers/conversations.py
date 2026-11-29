from __future__ import annotations

from fastapi import APIRouter

from app.routers import (
    conversation_ag_ui,
    conversation_ag_ui_commands,
    conversation_ag_ui_v1_read,
    conversation_agent_protocol,
    conversation_agent_protocol_sdk,
    conversation_branches,
    conversation_child_tasks,
    conversation_crud,
    conversation_files,
    conversation_followup,
    conversation_goals,
    conversation_history_evidence,
    conversation_inbox,
    conversation_messages,
    conversation_pinned_summaries,
    conversation_run_inputs,
    conversation_run_steers,
    conversation_runs,
    conversation_side_chats,
    conversation_traces,
    independent_chat_jobs,
)

router = APIRouter(tags=["conversations"])

router.include_router(conversation_crud.router)
router.include_router(conversation_goals.router)
router.include_router(conversation_child_tasks.router)
router.include_router(conversation_side_chats.router)
router.include_router(independent_chat_jobs.router)
router.include_router(conversation_traces.router)
router.include_router(conversation_runs.router)
router.include_router(conversation_run_inputs.router)
router.include_router(conversation_run_steers.router)
router.include_router(conversation_inbox.router)
router.include_router(conversation_ag_ui.router)
router.include_router(conversation_ag_ui_commands.router)
router.include_router(conversation_ag_ui_v1_read.router)
router.include_router(conversation_agent_protocol.router)
router.include_router(conversation_agent_protocol_sdk.router)
router.include_router(conversation_messages.router)
router.include_router(conversation_pinned_summaries.router)
router.include_router(conversation_branches.router)
router.include_router(conversation_files.router)
router.include_router(conversation_followup.router)
router.include_router(conversation_history_evidence.router)
