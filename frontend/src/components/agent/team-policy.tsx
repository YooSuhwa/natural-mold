'use client'

import { agentQueryKeys } from '@/lib/query-keys/agents'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { apiFetch } from '@/lib/api/client'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Switch } from '@/components/ui/switch'
import { Button } from '@/components/ui/button'

const fields = ['team_parent', 'team_peer'] as const
type Direction = (typeof fields)[number]
type Settings = Record<Direction, boolean | null>
type View = Settings & {
  revision: number
  budget_enabled: boolean
  effective: Settings
  ceiling: Settings
}

export function TeamPolicy({ agentId }: { agentId: string }) {
  const t = useTranslations('featureSettings')
  const qc = useQueryClient()
  const scope = currentOrgScope()
  const queryKey = agentQueryKeys.teamPolicy(agentId, scope.generation)
  const path = `/api/agents/${agentId}/team-policy`
  const query = useQuery({ queryKey, queryFn: () => apiFetch<View>(path), gcTime: 0, retry: false })
  const change = useMutation({
    mutationFn: (body: Settings & { revision: number }) =>
      apiFetch<View>(path, { method: 'PUT', body: JSON.stringify(body) }),
    onSuccess: (view) => {
      if (isOrgScopeCurrent(scope)) qc.setQueryData(queryKey, view)
    },
    onError: () => qc.invalidateQueries({ queryKey }),
  })
  const view = query.data
  if (!view || !query.isSuccess || !isOrgScopeCurrent(scope)) return null
  function save(field: Direction, value: boolean | null) {
    if (!view || change.isPending || !isOrgScopeCurrent(scope)) return
    const { revision, team_peer, team_parent } = view
    change.mutate({ revision, team_peer, team_parent, [field]: value })
  }
  return (
    <SettingsSectionCard title={t('team.title')} description={t('team.timing')}>
      {view.budget_enabled === false && (
        <p role="status" className="text-sm text-muted-foreground">
          {t('team.budgetStopped')}
        </p>
      )}
      {fields.map((field) => {
        const label = t(`features.agents.${field}.label`)
        return (
          <div
            key={field}
            className="flex min-h-12 flex-wrap items-center justify-between gap-2 py-1"
          >
            <div className="min-w-0 flex-1 text-sm">
              {label}
              <p className="text-xs text-muted-foreground">
                {!view.ceiling[field]
                  ? t('team.blocked')
                  : view[field] === null
                    ? t('team.default')
                    : view.effective[field]
                      ? t('team.on')
                      : t('team.off')}
              </p>
            </div>
            {view[field] !== null && (
              <Button
                size="sm"
                variant="ghost"
                aria-label={t('team.resetField', { label })}
                disabled={change.isPending}
                onClick={() => save(field, null)}
              >
                {t('team.reset')}
              </Button>
            )}
            <Switch
              aria-label={label}
              disabled={change.isPending || !view.ceiling[field]}
              checked={view.effective[field] === true}
              onCheckedChange={(next) => save(field, next)}
            />
          </div>
        )
      })}
      {change.isError && (
        <p role="alert" className="text-sm text-destructive">
          {t('team.failed')}
        </p>
      )}
    </SettingsSectionCard>
  )
}
