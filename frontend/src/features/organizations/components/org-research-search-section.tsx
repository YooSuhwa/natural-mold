'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { FormFieldShell } from '@/components/shared/form-field-shell'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { useResearchSearch, useSaveResearchSearch } from '@/lib/hooks/use-org-governance'
import type { ResearchSearchPolicyView, ResearchSearchProvider } from '@/lib/types/org-governance'
import { useOrgErrorMessage } from '../lib/error-message'
import { OrgSelectField } from './org-select-field'

const ORDERS = {
  off: [],
  tavily: ['tavily'],
  searxng: ['searxng'],
  tavilyFirst: ['tavily', 'searxng'],
  searxngFirst: ['searxng', 'tavily'],
} satisfies Record<string, ResearchSearchProvider[]>

const OPTIONS = ['off', 'tavily', 'searxng', 'tavilyFirst', 'searxngFirst'] as const

export function OrgResearchSearchSection({ orgId }: { orgId: string }) {
  const t = useTranslations('orgAdmin.researchSearch')
  const query = useResearchSearch(orgId)
  return (
    <SettingsSectionCard title={t('title')} description={t('description')}>
      {query.isLoading ? (
        <Skeleton className="h-24 w-full" />
      ) : query.data ? (
        <PolicyForm key={query.data.updated_at} orgId={orgId} view={query.data} />
      ) : (
        <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
      )}
    </SettingsSectionCard>
  )
}

function PolicyForm({ orgId, view }: { orgId: string; view: ResearchSearchPolicyView }) {
  const t = useTranslations('orgAdmin.researchSearch')
  const errorMessage = useOrgErrorMessage()
  const save = useSaveResearchSearch(orgId)
  const policy = view.policy
  const initialOrder =
    OPTIONS.find((key) => ORDERS[key].join() === policy?.providers.join()) ?? 'off'
  const [order, setOrder] = useState(initialOrder)
  const [endpoint, setEndpoint] = useState(policy?.searxng_endpoint ?? '')
  const [limit, setLimit] = useState(String(policy?.monthly_attempt_limit ?? 0))
  const providers: ResearchSearchProvider[] = ORDERS[order]
  const needsEndpoint = providers.includes('searxng')
  const searxngEndpoint = needsEndpoint ? endpoint.trim() : null
  const valid =
    /^\d+$/.test(limit) && Number(limit) <= 2147483647 && (!needsEndpoint || !!searxngEndpoint)
  const dirty =
    !policy ||
    initialOrder !== order ||
    policy.searxng_endpoint !== searxngEndpoint ||
    Number(limit) !== policy.monthly_attempt_limit
  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault()
        if (!valid || !dirty || save.isPending) return
        save.mutate(
          {
            data: {
              providers,
              searxng_endpoint: searxngEndpoint,
              monthly_attempt_limit: Number(limit),
            },
            version: view.updated_at,
          },
          {
            onSuccess: () => toast.success(t('saved')),
            onError: (error) => toast.error(errorMessage(error)),
          },
        )
      }}
    >
      {!policy && <p className="text-sm text-muted-foreground">{t('unconfigured')}</p>}
      <OrgSelectField
        id="research-search-providers"
        label={t('providers')}
        value={order}
        options={OPTIONS}
        optionLabel={(key) => t(`orders.${key}`)}
        onChange={setOrder}
      />
      {needsEndpoint && (
        <FormFieldShell id="research-search-endpoint" label={t('endpoint')}>
          <Input
            id="research-search-endpoint"
            type="url"
            required
            pattern="https://.+"
            maxLength={2048}
            value={endpoint}
            onChange={(event) => setEndpoint(event.target.value)}
          />
        </FormFieldShell>
      )}
      <FormFieldShell id="research-search-limit" label={t('limit')} description={t('limitHint')}>
        <Input
          id="research-search-limit"
          type="number"
          required
          min={0}
          max={2147483647}
          step={1}
          value={limit}
          onChange={(event) => setLimit(event.target.value)}
        />
      </FormFieldShell>
      <Button variant="outline" type="submit" disabled={!valid || !dirty || save.isPending}>
        {t('save')}
      </Button>
    </form>
  )
}
