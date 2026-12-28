'use client'

import { useState } from 'react'
import { Link2Icon, PlusIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { DialogShell } from '@/components/shared/dialog-shell'
import { Button } from '@/components/ui/button'
import { useConnectionCatalog, useConnections } from '@/lib/hooks/use-connections'
import type { Connection, ConnectionService } from '@/lib/types/connections'
import type { CredentialDefinition } from '@/lib/types/credential'
import { AccountRow } from './account-row'
import { ConnectionSetupDialog } from './connection-setup-dialog'

interface Props {
  definitions: CredentialDefinition[]
}

export function ConnectionManagement({ definitions }: Props) {
  const t = useTranslations('connections.profiles')
  const { scope, catalog } = useConnectionCatalog()
  if (!scope) return null
  if (catalog.isError)
    return (
      <Button variant="outline" onClick={() => void catalog.refetch()}>
        {t('retryCatalog')}
      </Button>
    )
  if (!catalog.data?.enabled) return null
  const local = definitions.map((definition) => ({
    provider_key: 'moldy',
    name: t('moldy'),
    definition_key: definition.key,
    display_name: definition.display_name,
  }))
  return <Manager key={scope} scope={scope} services={[...local, ...catalog.data.items]} />
}

interface ManagerProps {
  scope: string
  services: ConnectionService[]
}

function Manager({ scope, services }: ManagerProps) {
  const t = useTranslations('connections.profiles')
  const [open, setOpen] = useState(false)
  return (
    <>
      <Button variant="outline" className="pointer-coarse:min-h-11" onClick={() => setOpen(true)}>
        <Link2Icon aria-hidden className="size-4" />
        {t('title')}
      </Button>
      {open && <ManagerDialog scope={scope} services={services} onClose={() => setOpen(false)} />}
    </>
  )
}

function serviceKey(item: Connection | ConnectionService) {
  return JSON.stringify([item.provider_key, item.definition_key])
}

function ManagerDialog({ scope, services, onClose }: ManagerProps & { onClose: () => void }) {
  const t = useTranslations('connections.profiles')
  const profiles = useConnections(scope)
  const [setup, setSetup] = useState<Connection | 'new' | null>(null)
  if (setup && profiles.data)
    return (
      <ConnectionSetupDialog
        version={setup === 'new' ? profiles.data.version : setup.version}
        services={services}
        profile={setup === 'new' ? undefined : setup}
        onClose={() => setSetup(null)}
        onConnected={() => {
          setSetup(null)
          toast.success(t('connected'))
        }}
      />
    )
  const groups = new Map<string, Connection[]>()
  for (const profile of profiles.data?.items ?? []) {
    const key = serviceKey(profile)
    const group = groups.get(key) ?? []
    group.push(profile)
    groups.set(key, group)
  }
  return (
    <DialogShell
      open
      onOpenChange={(next) => {
        if (!next) onClose()
      }}
      size="lg"
    >
      <DialogShell.Header title={t('title')} description={t('description')} />
      <DialogShell.Body className="space-y-5">
        {profiles.isError ? (
          <ApiErrorState error={profiles.error} onRetry={() => void profiles.refetch()} />
        ) : !profiles.data ? (
          <p role="status" className="text-sm text-muted-foreground">
            {t('loading')}
          </p>
        ) : groups.size === 0 ? (
          <p className="text-sm text-muted-foreground">{t('empty')}</p>
        ) : (
          [...groups].map(([key, items]) => {
            const service = services.find((row) => serviceKey(row) === key)
            const first = items[0]
            const local = first.provider_key === 'moldy'
            const resources = Array.from(
              new Map(
                items.flatMap((profile) =>
                  profile.used_by.map((use) => [use.resource_type + use.resource_id, use] as const),
                ),
              ).values(),
            )
            const name = service?.name ?? (local ? t('moldy') : first.provider_key)
            return (
              <section key={key}>
                <h3 className="break-words text-sm font-semibold">
                  {name} · {service?.display_name ?? first.definition_key}
                </h3>
                {!local && items.length > 1 && !items.some((row) => row.is_default) && (
                  <p className="mt-1 text-sm text-muted-foreground">{t('chooseDefault')}</p>
                )}
                <ul className="divide-y divide-border">
                  {items.map((item) => (
                    <AccountRow
                      key={item.id}
                      profile={item}
                      available={!!service}
                      resources={resources}
                      onReconnect={() => setSetup(item)}
                    />
                  ))}
                </ul>
              </section>
            )
          })
        )}
      </DialogShell.Body>
      <DialogShell.Footer>
        <Button variant="outline" onClick={onClose}>
          {t('close')}
        </Button>
        <Button
          disabled={!services.length || !profiles.data || profiles.isFetching || profiles.isError}
          onClick={() => setSetup('new')}
        >
          <PlusIcon aria-hidden className="size-4" />
          {t('new')}
        </Button>
      </DialogShell.Footer>
    </DialogShell>
  )
}
