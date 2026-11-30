'use client'

import { SectionInstructions } from './section-instructions'
import { SectionSubAgents } from './section-sub-agents'
import { SectionModel } from './section-model'
import { ToolsMiddlewaresGrid } from './tools-middlewares-grid'
import { AgentLinkRequiredProvider } from '@/components/agent/link-required-context'
import { RuntimePolicySettings } from '@/components/agent/runtime-policy-settings'
import { useLinkedSubAgents } from '@/components/agent/use-linked-sub-agents'
import type { RuntimePolicyV1 } from '@/lib/types'

interface FormModeProps {
  systemPrompt: string
  onSystemPromptChange: (v: string) => void

  selectedSubAgentIds: Set<string>
  onToggleSubAgent: (id: string) => void
  /** 자기 자신 필터링용. 매뉴얼 페이지는 빈 문자열 전달. */
  currentAgentId: string

  modelId: string
  onModelIdChange: (v: string) => void
  temperature: number
  onTemperatureChange: (v: number) => void
  topP: number
  onTopPChange: (v: number) => void
  maxTokens: number
  onMaxTokensChange: (v: number) => void
  onResetModelParams: () => void
  fallbackIds?: string[]
  onFallbackIdsChange?: (ids: string[]) => void

  selectedToolIds: Set<string>
  onToggleTool: (id: string) => void
  selectedMcpToolIds: Set<string>
  onToggleMcpTool: (id: string) => void
  selectedSkillIds: Set<string>
  onToggleSkill: (id: string) => void
  selectedMiddlewareTypes: Set<string>
  onToggleMiddleware: (type: string) => void

  /** Only manual creation exposes the optional advanced runtime policy. */
  runtimePolicy?: RuntimePolicyV1 | null
  onRuntimePolicyChange?: (value: RuntimePolicyV1 | null) => void
  modelContextWindow?: number | null
  /** S29 "필수" marks; the agent editor only (creation has no links yet). */
  requiredLinkIds?: ReadonlySet<string>
  onToggleRequired?: (id: string) => void
}

const NO_REQUIRED: ReadonlySet<string> = new Set()

export function FormMode({
  systemPrompt,
  onSystemPromptChange,
  selectedSubAgentIds,
  onToggleSubAgent,
  currentAgentId,
  modelId,
  onModelIdChange,
  temperature,
  onTemperatureChange,
  topP,
  onTopPChange,
  maxTokens,
  onMaxTokensChange,
  onResetModelParams,
  fallbackIds,
  onFallbackIdsChange,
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
  const subAgents = useLinkedSubAgents(onRuntimePolicyChange ? selectedSubAgentIds : undefined)
  const content = (
    <div className="flex h-full min-h-0 flex-col gap-3 overflow-hidden p-4">
      <SectionInstructions
        systemPrompt={systemPrompt}
        onSystemPromptChange={onSystemPromptChange}
      />
      <SectionSubAgents
        selectedSubAgentIds={selectedSubAgentIds}
        onToggleSubAgent={onToggleSubAgent}
        currentAgentId={currentAgentId}
      />
      <SectionModel
        modelId={modelId}
        onModelIdChange={onModelIdChange}
        temperature={temperature}
        onTemperatureChange={onTemperatureChange}
        topP={topP}
        onTopPChange={onTopPChange}
        maxTokens={maxTokens}
        onMaxTokensChange={onMaxTokensChange}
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
      <ToolsMiddlewaresGrid
        selectedToolIds={selectedToolIds}
        onToggleTool={onToggleTool}
        selectedMcpToolIds={selectedMcpToolIds}
        onToggleMcpTool={onToggleMcpTool}
        selectedSkillIds={selectedSkillIds}
        onToggleSkill={onToggleSkill}
        selectedMiddlewareTypes={selectedMiddlewareTypes}
        onToggleMiddleware={onToggleMiddleware}
      />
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
