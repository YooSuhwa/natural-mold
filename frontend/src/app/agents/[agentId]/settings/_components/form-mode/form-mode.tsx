'use client'

import { useTranslations } from 'next-intl'

import { DraftPreview } from './draft-preview'
import { SectionInstructions, type ToolManifestSettings } from './section-instructions'
import { SectionSubAgents } from './section-sub-agents'
import { SectionModel } from './section-model'
import { ToolsMiddlewaresGrid, type ToolPins } from './tools-middlewares-grid'
import { HiddenLinksNotice } from '@/components/agent/hidden-links-notice'
import { AgentLinkRequiredProvider } from '@/components/agent/link-required-context'
import { TeamPolicy } from '@/components/agent/team-policy'
import { RuntimePolicySettings } from '@/components/agent/runtime-policy-settings'
import { useLinkedSubAgents } from '@/components/agent/use-linked-sub-agents'
import type { Agent, RuntimePolicyV1 } from '@/lib/types'

interface FormModeProps {
  disabled?: boolean
  systemPrompt: string
  onSystemPromptChange: (v: string) => void
  toolManifest?: ToolManifestSettings

  selectedSubAgentIds: Set<string>
  onToggleSubAgent: (id: string) => void
  currentAgentId: string

  modelId: string
  onModelIdChange: (v: string) => void
  onModelSaved?: (agent: Agent) => void
  temperature: number
  onTemperatureChange: (v: number) => void
  topP: number
  onTopPChange: (v: number) => void
  maxTokens: number
  onMaxTokensChange: (v: number) => void
  highReasoning: boolean
  onHighReasoningChange: (value: boolean) => void
  onResetModelParams: () => void
  fallbackIds?: string[]
  onFallbackIdsChange?: (ids: string[]) => void

  pins?: ToolPins
  selectedToolIds: Set<string>
  onToggleTool: (id: string) => void
  selectedMcpToolIds: Set<string>
  onToggleMcpTool: (id: string) => void
  selectedSkillIds: Set<string>
  onToggleSkill: (id: string) => void
  selectedMiddlewareTypes: Set<string>
  onToggleMiddleware: (type: string) => void

  runtimePolicy?: RuntimePolicyV1 | null
  onRuntimePolicyChange?: (value: RuntimePolicyV1 | null) => void
  modelContextWindow?: number | null
  requiredLinkIds?: ReadonlySet<string>
  onToggleRequired?: (id: string) => void
}

const NO_REQUIRED: ReadonlySet<string> = new Set()

export function FormMode({
  disabled,
  systemPrompt,
  onSystemPromptChange,
  toolManifest,
  selectedSubAgentIds,
  onToggleSubAgent,
  currentAgentId,
  modelId,
  onModelIdChange,
  onModelSaved,
  temperature,
  onTemperatureChange,
  topP,
  onTopPChange,
  maxTokens,
  onMaxTokensChange,
  highReasoning,
  onHighReasoningChange,
  onResetModelParams,
  fallbackIds,
  onFallbackIdsChange,
  pins,
  selectedToolIds,
  onToggleTool,
  selectedMcpToolIds,
  onToggleMcpTool,
  selectedSkillIds,
  onToggleSkill,
  selectedMiddlewareTypes,
  onToggleMiddleware,
  runtimePolicy,
  onRuntimePolicyChange,
  modelContextWindow,
  requiredLinkIds,
  onToggleRequired,
}: FormModeProps) {
  const t = useTranslations('agent.settings')
  const subAgents = useLinkedSubAgents(onRuntimePolicyChange ? selectedSubAgentIds : undefined)
  const sections = (
    <>
      <SectionInstructions
        systemPrompt={systemPrompt}
        onSystemPromptChange={onSystemPromptChange}
        toolManifest={toolManifest}
      />
      {!disabled && (
        <DraftPreview
          agentId={currentAgentId}
          draft={{
            system_prompt: systemPrompt,
            model_id: modelId || undefined,
            tool_ids: [...selectedToolIds],
            mcp_tool_ids: [...selectedMcpToolIds],
            skill_ids: [...selectedSkillIds],
            sub_agent_ids: [...selectedSubAgentIds],
            required_link_ids: requiredLinkIds ? [...requiredLinkIds] : undefined,
            runtime_policy: runtimePolicy ?? undefined,
          }}
        />
      )}
      <SectionSubAgents
        selectedSubAgentIds={selectedSubAgentIds}
        onToggleSubAgent={onToggleSubAgent}
        currentAgentId={currentAgentId}
      />
      {currentAgentId && disabled === false && <TeamPolicy agentId={currentAgentId} />}
      <SectionModel
        modelId={modelId}
        onModelIdChange={onModelIdChange}
        onModelSaved={onModelSaved}
        temperature={temperature}
        onTemperatureChange={onTemperatureChange}
        topP={topP}
        onTopPChange={onTopPChange}
        maxTokens={maxTokens}
        onMaxTokensChange={onMaxTokensChange}
        highReasoning={highReasoning}
        onHighReasoningChange={onHighReasoningChange}
        onReset={onResetModelParams}
        fallbackIds={fallbackIds}
        onFallbackIdsChange={onFallbackIdsChange}
      />
      {onRuntimePolicyChange ? (
        <RuntimePolicySettings
          value={runtimePolicy ?? null}
          onValueChange={onRuntimePolicyChange}
          contextWindow={modelContextWindow ?? null}
          surface="new-agent"
          collapsible
          subAgents={subAgents}
        />
      ) : null}
      {currentAgentId ? <HiddenLinksNotice agentId={currentAgentId} /> : null}
      <ToolsMiddlewaresGrid
        pins={pins}
        selectedToolIds={selectedToolIds}
        onToggleTool={onToggleTool}
        selectedMcpToolIds={selectedMcpToolIds}
        onToggleMcpTool={onToggleMcpTool}
        selectedSkillIds={selectedSkillIds}
        onToggleSkill={onToggleSkill}
        selectedMiddlewareTypes={selectedMiddlewareTypes}
        onToggleMiddleware={onToggleMiddleware}
      />
    </>
  )
  const content = (
    <div
      role="region"
      aria-label={t('formRegion')}
      tabIndex={0}
      className="h-full min-h-0 min-w-0 overflow-auto p-3 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring sm:p-4"
    >
      {disabled === undefined ? (
        <div className="flex min-w-0 flex-col gap-3">{sections}</div>
      ) : (
        <fieldset
          disabled={disabled}
          data-testid="agent-settings-form"
          className="flex min-w-0 flex-col gap-3"
        >
          {sections}
        </fieldset>
      )}
    </div>
  )
  if (!onToggleRequired) return content
  return (
    <AgentLinkRequiredProvider
      required={requiredLinkIds ?? NO_REQUIRED}
      onToggle={onToggleRequired}
    >
      {content}
    </AgentLinkRequiredProvider>
  )
}
