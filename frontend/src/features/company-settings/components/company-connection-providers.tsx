'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'

import { ApiErrorState } from '@/components/shared/api-error-state'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { ApiError } from '@/lib/api/client'
import { useConnectionProviders } from '@/lib/hooks/use-connection-providers'

interface Props {
  readonly tenantId: string
  readonly canEdit: boolean
}

function documentationLink(address: string) {
  if (!URL.canParse(address)) return null
  const url = new URL(address)
  if (url.protocol !== 'https:' || url.username || url.password) return null
  return url.href
}

export function CompanyConnectionProviders(props: Props) {
  if (!props.canEdit) return null
  return <Providers key={props.tenantId} tenantId={props.tenantId} />
}

function Providers({ tenantId }: Pick<Props, 'tenantId'>) {
  const t = useTranslations('connections.providers')
  const { list, save } = useConnectionProviders(tenantId)
  const [confirming, setConfirming] = useState<{ key: string; version: string } | null>(null)
  if (list.isError) return <ApiErrorState error={list.error} onRetry={() => void list.refetch()} />
  if (!list.data) return null
  const { items, version } = list.data
  const providers = items.filter((row) => row.provider_key !== 'moldy')
  if (!providers.length) return null
  const stale = save.error instanceof ApiError && save.error.code === 'stale_version'
  return (
    <SettingsSectionCard title={t('title')} description={t('description')}>
      <ul className="divide-y divide-border">
        {providers.map((provider) => {
          const { provider_key: key, name, token_storage: storage, enabled } = provider
          const link = documentationLink(provider.docs_url)
          const missing = !enabled && (!link || !storage.trim())
          const confirm = version && confirming?.key === key && confirming.version === version
          const label = enabled ? 'disable' : 'enable'
          return (
            <li key={key} className="space-y-3 py-4 first:pt-0 last:pb-0">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0 space-y-1">
                  <h3 className="break-words text-sm font-medium">{name}</h3>
                  <p className="text-sm text-muted-foreground">
                    {t(`kind.${provider.kind}`)} · {t(enabled ? 'on' : 'off')}
                  </p>
                </div>
                {!confirm && (
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={!version || missing || save.isPending || list.isFetching}
                    onClick={() => {
                      if (!version) return
                      save.reset()
                      setConfirming({ key, version })
                    }}
                  >
                    {t(label, { name })}
                  </Button>
                )}
              </div>
              <dl className="flex flex-wrap gap-x-2 text-sm">
                <dt className="text-muted-foreground">{t('storage')}</dt>
                <dd className="break-words">{storage}</dd>
              </dl>
              {link && (
                <a
                  className="inline-block text-sm underline underline-offset-2"
                  href={link}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  {t('docs')}
                </a>
              )}
              {missing && (
                <p role="alert" className="text-sm text-destructive">
                  {t('missing')}
                </p>
              )}
              {confirm && (
                <div className="space-y-2 rounded-md bg-muted p-3">
                  <p className="text-sm break-keep">
                    {t(enabled ? 'disablePrompt' : 'enablePrompt', { name })}
                  </p>
                  <div className="flex flex-wrap gap-2">
                    <Button
                      size="sm"
                      disabled={save.isPending || list.isFetching || missing}
                      onClick={() => {
                        if (!version) return
                        setConfirming(null)
                        save.mutate({ key, enabled: !enabled, version })
                      }}
                    >
                      {t(enabled ? 'disableConfirm' : 'enableConfirm')}
                    </Button>
                    <Button size="sm" variant="outline" onClick={() => setConfirming(null)}>
                      {t('cancel')}
                    </Button>
                  </div>
                </div>
              )}
            </li>
          )
        })}
      </ul>
      {(!version || save.isError) && (
        <p role="alert" className="mt-3 text-sm text-destructive">
          {t(!version ? 'noVersion' : stale ? 'stale' : 'failed')}
        </p>
      )}
    </SettingsSectionCard>
  )
}
