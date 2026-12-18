'use client'
import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { FormFieldShell } from '@/components/shared/form-field-shell'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { Select, SelectContent, SelectItem, SelectTrigger } from '@/components/ui/select'
import { useOrgErrorMessage } from '@/features/organizations/lib/error-message'
import { useCompanySearch, useTenantCredentials } from '@/lib/hooks/use-tenant-catalog'
import type { CompanySearchView, TenantCredential } from '@/lib/types/tenant-admin'

export function CompanySearchTab({ tenantId }: { tenantId: string }) {
  const t = useTranslations('orgAdmin.companySettings.search')
  const state = useCompanySearch(tenantId)
  const { query } = state
  const keys = useTenantCredentials(tenantId)
  return (
    <SettingsSectionCard title={t('title')} description={t('description')}>
      {query.isLoading || keys.isLoading ? (
        <Skeleton className="h-32 w-full" />
      ) : query.data && keys.data ? (
        <SearchForm
          key={query.data.updated_at}
          tenantId={tenantId}
          view={query.data}
          state={state}
          candidates={keys.data.filter(
            (k) =>
              k.definition_key === 'tavily' &&
              k.status === 'active' &&
              k.allowed_org_ids.length > 0,
          )}
        />
      ) : (
        <ApiErrorState
          error={query.error ?? keys.error}
          onRetry={() => {
            void query.refetch()
            void keys.refetch()
          }}
        />
      )}
    </SettingsSectionCard>
  )
}

function SearchForm({
  tenantId,
  view,
  candidates,
  state: { save, probe },
}: {
  tenantId: string
  view: CompanySearchView
  candidates: TenantCredential[]
  state: ReturnType<typeof useCompanySearch>
}) {
  const t = useTranslations('orgAdmin.companySettings.search')
  const errorMessage = useOrgErrorMessage()
  const [choice, setChoice] = useState(view.credential_id ?? 'off')
  const [price, setPrice] = useState(view.unit_price?.amount ?? '')
  const [consent, setConsent] = useState<string | null>(null)
  const key = candidates.find((k) => k.id === choice)
  const pending = save.isPending || probe.isPending
  const valid =
    (!price || (/^(?:0|[1-9]\d{0,9})(?:\.\d{1,8})?$/.test(price) && Number(price) > 0)) &&
    (choice === 'off' || !!key)
  const canTest = !!key && !!price && price === view.unit_price?.amount
  const storage = key
    ? 'search-probe/' + tenantId + '/' + key.id + '/' + key.updated_at + '/' + price
    : null
  const confirmed = !!storage && consent === storage
  const tested = probe.variables
  const currentResult =
    key && tested?.id === key.id && tested.revision === key.updated_at && tested.amount === price
      ? probe.data
      : undefined
  function test() {
    if (!confirmed || pending || !key || !canTest) return
    const token = sessionStorage.getItem(storage) ?? crypto.randomUUID()
    sessionStorage.setItem(storage, token)
    setConsent(null)
    probe.mutate(
      { id: key.id, token, revision: key.updated_at, amount: price },
      {
        onSuccess: (result) => {
          if (result.outcome !== 'unknown') sessionStorage.removeItem(storage)
        },
        onError: () => toast.error(t('probeError')),
      },
    )
  }
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">
        {view.configured
          ? t('current', { count: view.designated_org_count })
          : t(view.mode === 'disabled' ? 'disabled' : 'unconfigured')}
      </p>
      {!candidates.length && <p className="text-sm">{t('empty')}</p>}
      <FormFieldShell id="search-key" label={t('key')}>
        <Select
          disabled={pending}
          value={choice}
          onValueChange={(id) => {
            if (id) {
              setChoice(id)
              setConsent(null)
              probe.reset()
            }
          }}
        >
          <SelectTrigger id="search-key" className="w-full sm:w-64">
            <span>{key?.name ?? t(choice === 'off' ? 'disabled' : 'unavailable')}</span>
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="off">{t('disabled')}</SelectItem>
            {candidates.map((k) => (
              <SelectItem value={k.id} key={k.id}>
                {k.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </FormFieldShell>
      <FormFieldShell id="search-price" label={t('price')} description={t('priceHelp')}>
        <Input
          id="search-price"
          inputMode="decimal"
          value={price}
          disabled={pending}
          onChange={(e) => {
            setPrice(e.target.value)
            setConsent(null)
          }}
          className="sm:w-64"
        />
      </FormFieldShell>
      <Button
        disabled={pending || !valid}
        onClick={() =>
          save.mutate(
            {
              data: {
                mode: key ? 'bound' : 'disabled',
                credential_id: key?.id ?? null,
                unit_price: price ? { amount: price, currency: 'USD' } : null,
              },
              version: view.updated_at,
            },
            {
              onSuccess: () => toast.success(t('saved')),
              onError: (err) => toast.error(errorMessage(err)),
            },
          )
        }
      >
        {t('save')}
      </Button>
      {key && (
        <div className="space-y-3 border-t pt-4">
          <label className="flex items-center gap-2 text-sm">
            <Checkbox
              disabled={!canTest || pending}
              checked={confirmed}
              onCheckedChange={(checked) => setConsent(checked ? storage : null)}
            />
            {t('consent', { name: key.name })}
          </label>
          <Button variant="outline" disabled={pending || !canTest || !confirmed} onClick={test}>
            {t('test')}
          </Button>
          {currentResult && (
            <p role="status" className="text-sm">
              {t(currentResult.outcome)}
            </p>
          )}
        </div>
      )}
    </div>
  )
}
