'use client'

import { RuntimePolicySettings } from '@/components/agent/runtime-policy-settings'
import { OwnerOnlySection } from '@/components/agent/owner-only'
import { useLinkedSubAgents } from '@/components/agent/use-linked-sub-agents'
import type { AgentIdentityMode, RuntimePolicyV1 } from '@/lib/types'
import { AgentGuardrailCard } from '@/features/guardrails/components/agent-guardrail-card'
import { ToolApprovalSettings } from '@/features/tool-approval/components/tool-approval-settings'
import { AgentAppearancePanel, type AgentAppearanceImage } from './agent-appearance-panel'
import { AgentMemorySettingsSection } from './agent-memory-settings-section'
import { AgentMemoSection } from './agent-memo-section'
import { IdentitySettingsSection } from './identity-settings-section'

interface SettingsPanelProps {
  agentId: string
  imageUrl: string | null
  agentImage?: AgentAppearanceImage
  name: string
  identityMode: AgentIdentityMode
  onIdentityModeChange: (mode: AgentIdentityMode) => void
  runtimePolicy: RuntimePolicyV1 | null
  onRuntimePolicyChange?: (value: RuntimePolicyV1 | null) => void
  modelContextWindow: number | null
  showSharedMemo: boolean
  subAgentIds?: ReadonlySet<string>
}

export function SettingsPanel({
  agentId,
  imageUrl,
  agentImage,
  name,
  identityMode,
  onIdentityModeChange,
  runtimePolicy,
  onRuntimePolicyChange,
  modelContextWindow,
  showSharedMemo,
  subAgentIds,
}: SettingsPanelProps) {
  const subAgents = useLinkedSubAgents(subAgentIds)

  return (
    <div className="flex flex-col gap-3">
      <AgentAppearancePanel
        agentId={agentId}
        name={name}
        image={agentImage ?? { image_url: imageUrl }}
      />

      <OwnerOnlySection setting="identity_mode">
        <IdentitySettingsSection
          identityMode={identityMode}
          onIdentityModeChange={onIdentityModeChange}
        />
      </OwnerOnlySection>
      {onRuntimePolicyChange ? (
        <RuntimePolicySettings
          value={runtimePolicy}
          onValueChange={onRuntimePolicyChange}
          contextWindow={modelContextWindow}
          surface="existing-agent"
          subAgents={subAgents}
        />
      ) : null}
      {onRuntimePolicyChange ? (
        <OwnerOnlySection setting="tool_approval">
          <ToolApprovalSettings key={`approval-${agentId}`} agentId={agentId} />
        </OwnerOnlySection>
      ) : null}
      <AgentMemorySettingsSection agentId={agentId} />
      {showSharedMemo ? <AgentMemoSection key={agentId} agentId={agentId} /> : null}
      <AgentGuardrailCard agentId={agentId} />
    </div>
  )
}
