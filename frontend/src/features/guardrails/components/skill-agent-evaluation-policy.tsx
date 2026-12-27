'use client'

import { useId, useState } from 'react'
import { useTranslations } from 'next-intl'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { Switch } from '@/components/ui/switch'
import { ApiError } from '@/lib/api/client'
import { useSession } from '@/lib/auth/session'
import { useActiveOrganization } from '@/lib/hooks/use-organizations'
import { type AgentPolicyDraft, useSkillAgentPolicy } from '@/lib/hooks/use-skill-agent-policy'

type Props = { tenantId: string; isAdmin: boolean }

export function SkillAgentEvaluationPolicy({ tenantId, isAdmin }: Props) {
  const t = useTranslations('guardrails.skillAgent')
  const session = useSession()
  const org = useActiveOrganization()
  const current = org.activeOrganization
  const scope = JSON.stringify([tenantId, current?.id, session.data?.id, isAdmin])
  return (
    <SettingsSectionCard title={t('title')} description={t('description')}>
      {session.isLoading || org.isLoading ? (
        <p role="status">{t('loading')}</p>
      ) : session.isError || org.isError || !session.data || current?.tenant_id !== tenantId ? (
        <p role="alert">
          {t('unavailable')}{' '}
          <Button
            variant="outline"
            className="min-h-11"
            onClick={() => void Promise.all([session.refetch(), org.refetch()])}
          >
            {t('reload')}
          </Button>
        </p>
      ) : (
        <PolicyForm key={scope} scope={scope} tenantId={tenantId} isAdmin={isAdmin} />
      )}
    </SettingsSectionCard>
  )
}

function PolicyForm({ tenantId, isAdmin, scope }: Props & { scope: string }) {
  const t = useTranslations('guardrails.skillAgent')
  const id = useId()
  const { read, update } = useSkillAgentPolicy(tenantId, scope)
  const [draft, setDraft] = useState<AgentPolicyDraft | null>(null)
  const saved = read.data
  const denied = update.error instanceof ApiError && [401, 403, 404].includes(update.error.status)
  const changed = update.error instanceof ApiError && [412, 428].includes(update.error.status)
  const reload = () => {
    update.reset()
    void read.refetch()
  }
  if (read.isLoading) return <p role="status">{t('loading')}</p>
  if (read.isError || !saved || denied) {
    return (
      <p role="alert">
        {t(denied ? 'denied' : 'unavailable')}{' '}
        <Button variant="outline" className="min-h-11" disabled={read.isFetching} onClick={reload}>
          {t('reload')}
        </Button>
      </p>
    )
  }
  const stale = !update.isPending && draft && (draft.etag !== saved.etag || changed)
  const busy = update.isPending || read.isFetching
  const enabled = draft?.enabled ?? saved.enabled
  const state = (value: boolean) => t(value ? 'on' : 'off')
  return (
    <div className="space-y-3 text-body">
      {saved.invalid ? <p role="alert">{t(isAdmin ? 'repair' : 'invalid')}</p> : null}
      <p>{t('current', { value: state(saved.enabled) })}</p>
      {isAdmin ? (
        <>
          <div className="flex items-center gap-3">
            <Switch
              id={id}
              className="relative after:absolute after:-inset-x-1 after:-inset-y-3 data-checked:bg-primary-strong dark:data-checked:bg-primary-strong"
              checked={enabled}
              disabled={busy || !!stale}
              onCheckedChange={(next) => {
                update.reset()
                setDraft({ enabled: next, etag: saved.etag })
              }}
            />
            <label htmlFor={id} className="flex min-h-11 flex-1 items-center">
              {t('label')}
            </label>
          </div>
          {stale ? (
            <div role="alert" className="space-y-2">
              <p>{t('conflict', { value: state(enabled) })}</p>
              <div className="flex flex-wrap gap-2">
                <Button
                  variant="outline"
                  className="min-h-11"
                  disabled={busy}
                  onClick={() => {
                    setDraft(null)
                    reload()
                  }}
                >
                  {t('discard')}
                </Button>
                <Button
                  variant="outline"
                  className="min-h-11"
                  disabled={busy}
                  onClick={() => {
                    update.reset()
                    setDraft({ enabled, etag: saved.etag })
                  }}
                >
                  {t('keep')}
                </Button>
              </div>
            </div>
          ) : (
            <>
              {!busy && enabled !== saved.enabled && (
                <p role="status">{t('pending', { value: state(enabled) })}</p>
              )}
              {update.isError && <p role="alert">{t('failed')}</p>}
              <Button
                variant="outline"
                className="min-h-11"
                disabled={busy || (!saved.invalid && saved.enabled === enabled)}
                onClick={() =>
                  update.mutate({ enabled, etag: saved.etag }, { onSuccess: () => setDraft(null) })
                }
              >
                {t('save')}
              </Button>
              {update.isPending && <p role="status">{t('saving')}</p>}
              {update.isSuccess && !draft && <p role="status">{t('saved')}</p>}
            </>
          )}
        </>
      ) : (
        <p className="text-muted-foreground">{t('readOnly')}</p>
      )}
    </div>
  )
}
