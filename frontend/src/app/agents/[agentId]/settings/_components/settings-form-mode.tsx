'use client'

import { useAgentAccess } from '@/components/agent/agent-access-context'

import { buildAgentUpdateRequest, type AgentSettingsDraft } from '../_lib/agent-settings-draft'
import type { AgentSettingsDraftActions } from '../_hooks/use-agent-settings-draft'
import { FormMode } from './form-mode/form-mode'
import type { ToolManifestSettings } from './form-mode/section-instructions'

interface SettingsFormModeProps {
  agentId: string
  draft: AgentSettingsDraft
  actions: AgentSettingsDraftActions
  toolManifest?: ToolManifestSettings
}

export function SettingsFormMode({ agentId, draft, actions, toolManifest }: SettingsFormModeProps) {
  const { canEdit } = useAgentAccess()
  return (
    <FormMode
      disabled={!canEdit}
      draft={buildAgentUpdateRequest(draft)}
      systemPrompt={draft.systemPrompt}
      onSystemPromptChange={actions.setSystemPrompt}
      toolManifest={toolManifest}
      selectedSubAgentIds={draft.selectedSubAgentIds}
      onToggleSubAgent={actions.toggleSubAgent}
      currentAgentId={agentId}
      modelId={draft.modelId}
      onModelIdChange={actions.setModelId}
      onModelSaved={actions.adoptModel}
      temperature={draft.temperature}
      onTemperatureChange={actions.setTemperature}
      topP={draft.topP}
      onTopPChange={actions.setTopP}
      maxTokens={draft.maxTokens}
      onMaxTokensChange={actions.setMaxTokens}
      highReasoning={draft.highReasoning}
      onHighReasoningChange={actions.setHighReasoning}
      onResetModelParams={actions.resetModelParams}
      fallbackIds={draft.fallbackIds}
      onFallbackIdsChange={actions.setFallbackIds}
      pins={{ tool: draft.pinnedToolIds, mcp: draft.pinnedMcpToolIds, toggle: actions.togglePin }}
      selectedToolIds={draft.selectedToolIds}
      onToggleTool={actions.toggleTool}
      selectedMcpToolIds={draft.selectedMcpToolIds}
      onToggleMcpTool={actions.toggleMcpTool}
      selectedSkillIds={draft.selectedSkillIds}
      onToggleSkill={actions.toggleSkill}
      selectedMiddlewareTypes={draft.selectedMiddlewareTypes}
      onToggleMiddleware={actions.toggleMiddleware}
      requiredLinkIds={draft.requiredLinkIds}
      onToggleRequired={actions.toggleRequired}
    />
  )
}
