import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { useGuardrailErrorMessage } from '@/features/guardrails/lib/labels'
import { mcpApi } from '@/lib/api/mcp'
import { toolsApi } from '@/lib/api/tools'
import { mcpServerQueryKeys } from '@/lib/query-keys/mcp-servers'
import { toolApprovalQueryKeys } from '@/lib/query-keys/tool-approval'
import { toolQueryKeys } from '@/lib/query-keys/tools'
import type { ToolTier, ToolTierUpdate } from '@/lib/types/guardrails'
import { ToolTierControl } from './tool-tier-control'

export function ManagedToolTier({
  target,
  toolId,
  serverId,
  canEdit,
}: {
  target: ToolTier
  toolId: string
  serverId?: string
  canEdit: boolean
}) {
  const t = useTranslations('guardrails.toolPolicies')
  const errorMessage = useGuardrailErrorMessage()
  const cache = useQueryClient()
  const version = target.tierVersion
  const save = useMutation({
    mutationFn: ({ change, reviewed }: { change: ToolTierUpdate; reviewed: string }) =>
      serverId
        ? mcpApi.setToolTier(serverId, toolId, change, reviewed)
        : toolsApi.setTier(toolId, change, reviewed),
    onSuccess: () => toast.success(t('tierSaved')),
    onError: (error) => toast.error(errorMessage(error)),
    onSettled: () =>
      Promise.all([
        cache.invalidateQueries({
          queryKey: serverId ? mcpServerQueryKeys.detail(serverId) : toolQueryKeys.all,
        }),
        cache.invalidateQueries({ queryKey: toolApprovalQueryKeys.all }),
        ...(serverId ? [cache.invalidateQueries({ queryKey: mcpServerQueryKeys.allTools })] : []),
      ]),
  })
  const missingVersion =
    canEdit &&
    target.tier_editable &&
    target.effective_tier != null &&
    target.effective_tier < 3 &&
    !version
  return (
    <>
      <ToolTierControl
        key={[toolId, target.effective_tier, target.tool_fingerprint, version].join('/')}
        target={target}
        busy={save.isPending}
        onSave={
          canEdit && version ? (change) => save.mutate({ change, reviewed: version }) : undefined
        }
      />
      {missingVersion ? (
        <p className="text-sm text-destructive" role="alert">
          {t('missingVersion')}
        </p>
      ) : null}
    </>
  )
}
