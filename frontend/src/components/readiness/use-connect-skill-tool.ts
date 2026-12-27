'use client'

import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { useLinkSkillTool } from '@/lib/hooks/use-readiness'
import { DelegationDeclinedError } from '@/lib/sharing/delegation-confirm-request'
import type { ReadinessToolCandidate } from '@/lib/types/readiness'

export function useConnectSkillTool(agentId: string) {
  const t = useTranslations('readiness.panel')
  const link = useLinkSkillTool(agentId)

  async function connect(tool: ReadinessToolCandidate) {
    try {
      await link.mutateAsync(tool)
      toast.success(t('toolConnected', { name: tool.name }))
    } catch (error) {
      if (!(error instanceof DelegationDeclinedError)) toast.error(t('toolConnectFailed'))
    }
  }

  return { connect, pending: link.isPending }
}
