'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import {
  isStaleConnection,
  useConnectionCatalog,
  useConnectionChanges,
  useConnections,
} from '@/lib/hooks/use-connections'
import { useBindCredential } from '@/lib/hooks/use-readiness'
import type {
  BindableConnectionTarget,
  ProviderConnectionTarget,
} from '@/lib/chat/connection-requirement'
import type { Connection, ConnectionService } from '@/lib/types/connections'
import { ConnectionSetupDialog } from './connection-setup-dialog'

type Target = ProviderConnectionTarget | BindableConnectionTarget

interface Props {
  target: Target
  canContinue?: () => boolean
  onConnected: () => void
  disabled?: boolean
  retryLabel?: string
}

export function AccountPicker(props: Props) {
  const { target } = props
  const t = useTranslations('connections.profiles')
  const { scope, catalog } = useConnectionCatalog()
  const external = target.resourceType === 'provider'
  if (!scope || !target.definitionKey) return null
  if (catalog.isError)
    return (
      <Button size="sm" variant="outline" onClick={() => void catalog.refetch()}>
        {t('retryCatalog')}
      </Button>
    )
  if (!catalog.data) return null
  if (!catalog.data.enabled) return external ? <p role="alert">{t('unavailable')}</p> : null
  const service = external
    ? catalog.data.items.find(
        (row) =>
          row.provider_key === target.providerKey && row.definition_key === target.definitionKey,
      )
    : {
        provider_key: 'moldy',
        name: t('moldy'),
        definition_key: target.definitionKey,
        display_name: target.resourceName,
      }
  if (!service) return <p role="alert">{t('unavailable')}</p>
  return <Picker key={JSON.stringify([scope, target])} {...props} scope={scope} service={service} />
}

function Picker({
  scope,
  service,
  target,
  canContinue,
  onConnected,
  disabled,
  retryLabel,
}: Props & {
  scope: string
  service: ConnectionService
}) {
  const t = useTranslations('connections.profiles')
  const profiles = useConnections(scope, service.definition_key)
  const bind = useBindCredential()
  const { update } = useConnectionChanges()
  const [setup, setSetup] = useState<Connection | 'new' | null>(null)
  const [failed, setFailed] = useState<'issue.stale' | 'saveFailed' | null>(null)
  const [chooseDefault, setChooseDefault] = useState(false)
  const [retryAccount, setRetryAccount] = useState<string | null>(null)
  const external = target.resourceType === 'provider'
  const pinned = external ? target.profileId : null
  const pending = disabled || bind.isPending || update.isPending
  const accounts =
    profiles.data?.items.filter(
      (account) =>
        account.provider_key === service.provider_key &&
        account.definition_key === service.definition_key &&
        (!pinned || account.id === pinned),
    ) ?? []
  function fail(error: unknown) {
    setFailed(isStaleConnection(error) ? 'issue.stale' : 'saveFailed')
  }
  function finish() {
    if (canContinue?.() !== false) onConnected()
  }
  function providerReady(id: string) {
    if (canContinue?.() === false) return
    if (retryLabel) setRetryAccount(id)
    else finish()
  }
  function selected(account: Connection) {
    return external
      ? account.is_default
      : account.used_by.some(
          (item) =>
            item.resource_type === target.resourceType &&
            item.resource_id === target.resourceId &&
            item.is_default,
        )
  }

  function select(account: Connection) {
    if (
      canContinue?.() === false ||
      pending ||
      account.definition_key !== service.definition_key ||
      account.provider_key !== service.provider_key ||
      (pinned && account.id !== pinned)
    )
      return
    setSetup(null)
    setChooseDefault(false)
    setFailed(null)
    setRetryAccount(null)
    if (account.status !== 'active') {
      setSetup(account)
      return
    }
    if (setup && !pinned && !selected(account)) {
      if (!external && setup === 'new') setFailed('issue.stale')
      else setChooseDefault(true)
      return
    }
    if (external) {
      if (pinned || account.is_default) {
        providerReady(account.id)
        return
      }
      update.mutate(
        { id: account.id, version: account.version, changes: { is_default: true } },
        {
          onSuccess: (updated) => {
            if (updated.id === account.id && updated.status === 'active' && updated.is_default)
              providerReady(updated.id)
            else setFailed('saveFailed')
          },
          onError: fail,
        },
      )
      return
    }
    if (setup) {
      finish()
      return
    }
    bind.mutate(
      {
        resourceType: target.resourceType,
        resourceId: target.resourceId,
        profileId: account.id,
        version: account.version,
        isDefault: true,
      },
      { onSuccess: finish, onError: fail },
    )
  }

  const canRetry =
    !profiles.isError &&
    accounts.some(
      (account) =>
        account.id === retryAccount &&
        account.status === 'active' &&
        (pinned || account.is_default),
    )
  if (retryLabel && canRetry)
    return (
      <div className="space-y-3">
        <p role="status" className="text-sm">
          {t('connected')}
        </p>
        <Button disabled={pending || profiles.isFetching} onClick={finish}>
          {retryLabel}
        </Button>
      </div>
    )
  return (
    <section className="space-y-2">
      <h3 className="text-sm font-medium">{t('select')}</h3>
      <p className="text-xs text-muted-foreground">
        {t(pinned ? 'fixed' : external ? 'providerPrompt' : 'localPrompt')}
      </p>
      {chooseDefault && (
        <p role="status" className="text-sm">
          {t('chooseDefault')}
        </p>
      )}
      {profiles.isError ? (
        <Button size="sm" variant="outline" onClick={() => void profiles.refetch()}>
          {t('retry')}
        </Button>
      ) : !profiles.data ? (
        <p role="status" className="text-sm">
          {t('loading')}
        </p>
      ) : accounts.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t(pinned ? 'profileMissing' : 'empty')}</p>
      ) : (
        <ul className="space-y-2">
          {accounts.map((account) => {
            const reconnect = !!pinned || account.status !== 'active'
            const current = selected(account)
            return (
              <li
                className="flex flex-wrap items-center gap-2 rounded-md border border-border p-3"
                key={account.id}
              >
                <div className="min-w-0 flex-1">
                  <p className="break-words text-sm font-medium">{account.label}</p>
                  <p className="text-xs text-muted-foreground">
                    {account.account_hint && <>{account.account_hint} · </>}
                    {t(`status.${account.status}`)}
                    {current && <> · {t('default')}</>}
                  </p>
                </div>
                <Button
                  size="sm"
                  disabled={pending || profiles.isFetching}
                  aria-label={t(reconnect ? 'reconnectNamed' : 'useNamed', {
                    label: account.label,
                  })}
                  onClick={() => {
                    if (canContinue?.() === false) return
                    if (reconnect) setSetup(account)
                    else select(account)
                  }}
                >
                  {t(reconnect ? 'reconnect' : 'use')}
                </Button>
              </li>
            )
          })}
        </ul>
      )}
      {!pinned && profiles.data && !profiles.isError && (
        <Button
          size="sm"
          variant="outline"
          disabled={pending || profiles.isFetching}
          onClick={() => {
            if (canContinue?.() !== false) setSetup('new')
          }}
        >
          {t('new')}
        </Button>
      )}
      {(failed || (retryAccount && !profiles.isFetching && !profiles.isError)) && (
        <p role="alert" className="text-sm text-destructive">
          {t(failed ?? 'saveFailed')}
        </p>
      )}
      {setup && profiles.data && (
        <ConnectionSetupDialog
          version={setup === 'new' ? profiles.data.version : setup.version}
          profile={setup === 'new' ? undefined : setup}
          resource={external ? undefined : { type: target.resourceType, id: target.resourceId }}
          services={[service]}
          canContinue={canContinue}
          onClose={() => setSetup(null)}
          onConnected={select}
        />
      )}
    </section>
  )
}
