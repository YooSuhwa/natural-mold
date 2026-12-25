'use client'

import { useTranslations } from 'next-intl'

import { type AgentModelKey, useAgentAccess } from '@/components/agent/agent-access-context'
import { useRefusedModels } from '@/components/agent/use-refused-models'
import { ModelReconnect } from '@/components/model/model-reconnect'
import { useCredentials } from '@/lib/hooks/use-credentials'
import type { Agent } from '@/lib/types'
import type { Model } from '@/lib/types/model'
import { credentialDefinition } from '@/lib/utils/credential-resolution'

function sameRoute(left: Model, right: Model) {
  const address = (model: Model) => (model.base_url ?? '').replace(/\/+$/, '')
  return left.provider === right.provider && address(left) === address(right)
}

export function ModelKeyNote({
  models,
  modelId,
  onSaved,
}: {
  models: readonly Model[] | undefined
  modelId: string
  onSaved?: (agent: Agent) => void
}) {
  const t = useTranslations('agent.settings.modelKey')
  const { canEdit, ownerOnly, modelKey } = useAgentAccess()
  const refused = useRefusedModels().models
  const chosen = models?.find((model) => model.id === modelId)
  if (!canEdit || !modelKey || !chosen) return null
  const current = models?.find((model) => model.id === modelKey.modelId)
  if (!ownerOnly.has('model_connection')) {
    return modelKey.credentialId ? (
      <OwnerNote modelKey={modelKey} chosen={chosen} current={current} onSaved={onSaved} />
    ) : null
  }
  if (!refused.has(chosen.id)) return null
  return (
    <p role="alert" className="text-xs text-destructive">
      {modelKey.connected && current && !sameRoute(chosen, current)
        ? t('editorConnected', { provider: current.provider })
        : t('editor')}
    </p>
  )
}

function OwnerNote({
  modelKey,
  chosen,
  current,
  onSaved,
}: {
  modelKey: AgentModelKey
  chosen: Model
  current: Model | undefined
  onSaved?: (agent: Agent) => void
}) {
  const t = useTranslations('agent.settings.modelKey')
  const { data: credentials } = useCredentials()
  const key = credentials?.find((credential) => credential.id === modelKey.credentialId)
  const wrongKey = !!key && key.definition_key !== credentialDefinition(chosen.provider)
  const saved = chosen.id === modelKey.modelId
  const unsure = !current && !saved && !wrongKey
  if (!wrongKey && !unsure && (!current || sameRoute(chosen, current))) return null
  return (
    <div role="alert" className="space-y-2">
      <p className="text-xs text-destructive">
        {t(saved ? 'ownerSaved' : unsure ? 'ownerUnsure' : 'ownerChosen')}
      </p>
      <ModelReconnect agentId={modelKey.agentId} modelId={chosen.id} onSaved={onSaved} />
    </div>
  )
}
