'use client'
import { useState } from 'react'
import { useFormatter, useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { FormFieldShell } from '@/components/shared/form-field-shell'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Switch } from '@/components/ui/switch'
import { Skeleton } from '@/components/ui/skeleton'
import { useResearchWeb } from '@/lib/hooks/use-org-governance'
import type { WebPolicyView } from '@/lib/types/org-governance'
import { useOrgErrorMessage } from '../lib/error-message'
import { OrgSelectField } from './org-select-field'

export function OrgWebSection({ orgId }: { orgId: string }) {
  const t = useTranslations('orgAdmin.webPolicy')
  const format = useFormatter()
  const { query, readiness, save } = useResearchWeb(orgId)
  const current = readiness.data
  return (
    <SettingsSectionCard title={t('title')} description={t('description')}>
      {current ? (
        <div className="mb-4 space-y-1 text-sm">
          <p>
            {t('balance', {
              count: current.remaining,
              date: format.dateTime(new Date(current.resets_at), {
                dateStyle: 'medium',
                timeStyle: 'short',
              }),
            })}
          </p>
          {(['tavily', 'searxng'] as const).map((id) => (
            <p key={id}>
              {t(id)} · {current.providers[id].ready ? t('ready') : t('blocked')} ·{' '}
              {t(id === 'tavily' ? 'companyCost' : 'organizationCost')}
              {!current.providers[id].ready && current.providers[id].reason && (
                <span className="block text-xs text-muted-foreground">
                  {t.has(`reasons.${current.providers[id].reason}`)
                    ? t(`reasons.${current.providers[id].reason}`)
                    : t('blocked')}
                </span>
              )}
            </p>
          ))}
        </div>
      ) : readiness.isError ? (
        <ApiErrorState error={readiness.error} onRetry={() => void readiness.refetch()} />
      ) : null}
      {query.isLoading ? (
        <Skeleton className="h-24 w-full" />
      ) : query.data ? (
        <WebForm key={query.data.updated_at} view={query.data} save={save} />
      ) : (
        <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
      )}
    </SettingsSectionCard>
  )
}
function WebForm({
  view,
  save,
}: {
  view: WebPolicyView
  save: ReturnType<typeof useResearchWeb>['save']
}) {
  const t = useTranslations('orgAdmin.webPolicy')
  const message = useOrgErrorMessage()
  const [form, setForm] = useState(view.policy)
  const [domains, setDomains] = useState(form.allowed_domains.join(', '))
  const [limit, setLimit] = useState(String(form.monthly_fetch_limit))
  return (
    <div className="space-y-4">
      {(['general_search_enabled', 'fetch_enabled'] as const).map((field) => (
        <label key={field} className="flex items-center gap-2 text-sm">
          <Switch
            checked={form[field]}
            onCheckedChange={(checked) => setForm({ ...form, [field]: checked })}
          />
          {t(field)}
        </label>
      ))}
      <OrgSelectField
        id="web-mode"
        label={t('mode')}
        value={form.max_mode}
        options={['standard', 'extended', 'deep'] as const}
        optionLabel={(mode) => t(mode)}
        onChange={(max_mode) => setForm({ ...form, max_mode })}
      />
      <FormFieldShell id="web-limit" label={t('limit')}>
        <Input
          id="web-limit"
          inputMode="numeric"
          value={limit}
          onChange={(e) => setLimit(e.target.value)}
        />
      </FormFieldShell>
      <FormFieldShell id="web-domains" label={t('domains')} description={t('domainsHelp')}>
        <Input id="web-domains" value={domains} onChange={(e) => setDomains(e.target.value)} />
      </FormFieldShell>
      <Button
        variant="outline"
        disabled={save.isPending || !/^\d+$/.test(limit) || Number(limit) > 2147483647}
        onClick={() =>
          save.mutate(
            {
              version: view.updated_at,
              data: {
                ...form,
                monthly_fetch_limit: Number(limit),
                allowed_domains: domains
                  .split(',')
                  .map((s) => s.trim())
                  .filter(Boolean),
              },
            },
            { onSuccess: () => toast.success(t('saved')), onError: (e) => toast.error(message(e)) },
          )
        }
      >
        {t('save')}
      </Button>
    </div>
  )
}
