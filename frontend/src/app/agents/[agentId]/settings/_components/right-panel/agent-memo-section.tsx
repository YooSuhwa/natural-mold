'use client'

import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Switch } from '@/components/ui/switch'
import {
  useAgentMemo,
  useAgentMemoProposals,
  useDecideAgentMemoProposal,
  useSetAgentMemoEnabled,
} from '@/lib/hooks/use-memory'
import type { AgentMemoDecision } from '@/lib/types/memory'

export function AgentMemoSection({ agentId }: { agentId: string }) {
  const t = useTranslations('agent.settings.sharedMemo')
  const tMemory = useTranslations('appSettings.memory')
  const tApiError = useTranslations('common.apiError')
  const memo = useAgentMemo(agentId)
  const proposals = useAgentMemoProposals(agentId)
  const setEnabled = useSetAgentMemoEnabled(agentId)
  const decide = useDecideAgentMemoProposal(agentId)

  async function changeEnabled(enabled: boolean) {
    try {
      await setEnabled.mutateAsync(enabled)
    } catch {
      toast.error(t('changeFailed'))
    }
  }

  async function review(proposalId: string, decision: AgentMemoDecision) {
    try {
      await decide.mutateAsync({ proposalId, decision })
      toast.success(t(decision === 'approve' ? 'approved' : 'rejected'))
    } catch {
      toast.error(t('decisionFailed'))
    }
  }

  return (
    <SettingsSectionCard title={t('title')} description={t('notice')}>
      <div className="space-y-4">
        {memo.isError ? (
          <div className="flex items-center justify-between gap-3">
            <p role="alert" className="text-sm text-muted-foreground">
              {t('loadMemoFailed')}
            </p>
            <Button type="button" size="sm" variant="outline" onClick={() => void memo.refetch()}>
              {tApiError('retry')}
            </Button>
          </div>
        ) : memo.data ? (
          <div className="space-y-2">
            <label className="flex items-center justify-between gap-3 text-sm">
              {t('enabled')}
              <Switch
                checked={setEnabled.isPending ? setEnabled.variables : memo.data.enabled}
                disabled={setEnabled.isPending}
                onCheckedChange={(enabled) => void changeEnabled(enabled)}
              />
            </label>
            {memo.data.content ? (
              <details className="text-sm">
                <summary className="cursor-pointer text-muted-foreground">
                  {t('currentMemo')}
                </summary>
                <p className="moldy-muted-panel mt-2 whitespace-pre-wrap break-words p-3">
                  {memo.data.content}
                </p>
              </details>
            ) : null}
          </div>
        ) : (
          <p role="status" className="text-sm text-muted-foreground">
            {t('loading')}
          </p>
        )}

        <div className="space-y-3 border-t pt-4">
          <h3 className="text-sm font-medium">{t('pending')}</h3>
          {proposals.isError ? (
            <div className="flex items-center justify-between gap-3">
              <p role="alert" className="text-sm text-muted-foreground">
                {t('loadProposalsFailed')}
              </p>
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => void proposals.refetch()}
              >
                {tApiError('retry')}
              </Button>
            </div>
          ) : proposals.isPending ? (
            <p role="status" className="text-sm text-muted-foreground">
              {t('loading')}
            </p>
          ) : proposals.data.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t('empty')}</p>
          ) : (
            <ul className="divide-y">
              {proposals.data.map((proposal) => (
                <li key={proposal.id} className="space-y-2 py-3 first:pt-0 last:pb-0">
                  <p className="whitespace-pre-wrap break-words text-sm">{proposal.content}</p>
                  {proposal.reason ? (
                    <p className="break-words text-xs text-muted-foreground">
                      {t('reason', { reason: proposal.reason })}
                    </p>
                  ) : null}
                  <div className="flex flex-wrap items-center gap-1.5">
                    {Object.entries(proposal.flags ?? {})
                      .filter(([, active]) => active)
                      .map(([flag]) => (
                        <Badge key={flag} variant="outline">
                          {tMemory.has(`flags.${flag}`)
                            ? tMemory(`flags.${flag}`)
                            : tMemory('flags.unknown', { flag })}
                        </Badge>
                      ))}
                  </div>
                  <div className="flex flex-wrap justify-end gap-2">
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={decide.isPending}
                      onClick={() => void review(proposal.id, 'reject')}
                    >
                      {t('reject')}
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      disabled={decide.isPending}
                      onClick={() => void review(proposal.id, 'approve')}
                    >
                      {t('approve')}
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </SettingsSectionCard>
  )
}
