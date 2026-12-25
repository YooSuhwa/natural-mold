'use client'

import { useMemo } from 'react'

import type { AgentSettingsDraft } from '../_lib/agent-settings-draft'
import type { AgentSettingsDraftActions } from './use-agent-settings-draft'

export function useVisualControlled(draft: AgentSettingsDraft, actions: AgentSettingsDraftActions) {
  const state = useMemo(
    () => ({
      name: draft.name,
      description: draft.description,
      systemPrompt: draft.systemPrompt,
      modelId: draft.modelId,
      fallbackIds: draft.fallbackIds,
      temperature: draft.temperature,
      topP: draft.topP,
      maxTokens: draft.maxTokens,
      highReasoning: draft.highReasoning,
      selectedToolIds: draft.selectedToolIds,
      selectedMcpToolIds: draft.selectedMcpToolIds,
      selectedSkillIds: draft.selectedSkillIds,
      selectedSubAgentIds: draft.selectedSubAgentIds,
      selectedMiddlewareTypes: draft.selectedMiddlewareTypes,
    }),
    [draft],
  )
  const handlers = useMemo(
    () => ({
      onFinishEditing: actions.finishEditing,
      onToggleTool: actions.toggleTool,
      onToggleMcpTool: actions.toggleMcpTool,
      onToggleSkill: actions.toggleSkill,
      onToggleSubAgent: actions.toggleSubAgent,
      onToggleMiddleware: actions.toggleMiddleware,
    }),
    [actions],
  )
  return { state, handlers }
}
