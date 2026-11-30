'use client'

import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { ImagePlusIcon, RefreshCwIcon, Loader2Icon } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { AgentAvatar } from '@/components/agent/agent-avatar'
import { RuntimePolicySettings } from '@/components/agent/runtime-policy-settings'
import { useLinkedSubAgents } from '@/components/agent/use-linked-sub-agents'
import { useGenerateAgentImage } from '@/lib/hooks/use-agents'
import type { AgentIdentityMode, RuntimePolicyV1 } from '@/lib/types'
import { AgentGuardrailCard } from '@/features/guardrails/components/agent-guardrail-card'
import { ToolApprovalSettings } from '@/features/tool-approval/components/tool-approval-settings'
import { AgentMemorySettingsSection } from './agent-memory-settings-section'
import { AgentMemoSection } from './agent-memo-section'
import { IdentitySettingsSection } from './identity-settings-section'

interface SettingsPanelProps {
  agentId: string
  imageUrl: string | null
  name: string
  identityMode: AgentIdentityMode
  onIdentityModeChange: (mode: AgentIdentityMode) => void
  runtimePolicy: RuntimePolicyV1 | null
  onRuntimePolicyChange?: (value: RuntimePolicyV1 | null) => void
  modelContextWindow: number | null
  showSharedMemo: boolean
  /** The draft's connected subagents, for the background-run settings. */
  subAgentIds?: ReadonlySet<string>
}

export function SettingsPanel({
  agentId,
  imageUrl,
  name,
  identityMode,
  onIdentityModeChange,
  runtimePolicy,
  onRuntimePolicyChange,
  modelContextWindow,
  showSharedMemo,
  subAgentIds,
}: SettingsPanelProps) {
  const t = useTranslations('agent.settings')
  const tc = useTranslations('common')
  const { mutate: generateImage, isPending } = useGenerateAgentImage(agentId)
  const subAgents = useLinkedSubAgents(subAgentIds)

  function handleGenerate() {
    generateImage(undefined, {
      onSuccess: () => toast.success(t('image.success')),
      onError: () => toast.error(t('image.failed')),
    })
  }

  function handleRemove() {
    // 이미지 제거 API는 다음 PR — placeholder
    toast.info(tc('comingSoon.default'))
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="moldy-card flex flex-col items-center gap-4 p-6">
        <div className="relative">
          <AgentAvatar imageUrl={imageUrl} name={name} size="xl" />
          {isPending && (
            <div className="absolute inset-0 flex items-center justify-center rounded-full bg-background/60">
              <Loader2Icon className="size-10 animate-spin text-primary-strong" />
            </div>
          )}
        </div>

        {isPending && (
          <div className="w-52 space-y-1.5">
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
              <div className="h-full animate-[progress_30s_ease-out_forwards] rounded-full bg-primary" />
            </div>
            <p className="text-center text-xs text-muted-foreground">{t('image.generating')}</p>
          </div>
        )}

        <div className="flex flex-col items-center gap-2">
          <Button variant="outline" size="sm" onClick={handleGenerate} disabled={isPending}>
            {imageUrl ? (
              <>
                <RefreshCwIcon className="size-4" />
                {t('image.regenerate')}
              </>
            ) : (
              <>
                <ImagePlusIcon className="size-4" />
                {t('image.generate')}
              </>
            )}
          </Button>
          {imageUrl && (
            <Button variant="ghost" size="sm" onClick={handleRemove} disabled={isPending}>
              {t('imageRemove')}
            </Button>
          )}
        </div>
      </div>

      <IdentitySettingsSection
        identityMode={identityMode}
        onIdentityModeChange={onIdentityModeChange}
      />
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
        <ToolApprovalSettings
          agentId={agentId}
          value={runtimePolicy}
          onValueChange={onRuntimePolicyChange}
        />
      ) : null}
      <AgentMemorySettingsSection agentId={agentId} />
      {showSharedMemo ? <AgentMemoSection key={agentId} agentId={agentId} /> : null}
      <AgentGuardrailCard agentId={agentId} />
    </div>
  )
}
