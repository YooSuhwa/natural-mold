'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { useQueryClient } from '@tanstack/react-query'
import { DynamicFieldsForm, validateFields } from '@/components/shared/dynamic-fields-form'
import { DialogShell } from '@/components/shared/dialog-shell'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { useConnectionSetup } from '@/lib/hooks/use-connection-setup'
import { refreshConnections } from '@/lib/hooks/use-connections'
import type { Connection, ConnectionService, ConnectionStart } from '@/lib/types/connections'

interface Props {
  version: string
  services: ConnectionService[]
  profile?: Connection
  resource?: ConnectionStart['resource']
  canContinue?: () => boolean
  onConnected: (profile: Connection) => void
  onClose: () => void
}

function serviceKey(service: ConnectionService) {
  return JSON.stringify([service.provider_key, service.definition_key])
}

export function ConnectionSetupDialog({
  services,
  version,
  profile,
  resource,
  canContinue,
  onConnected,
  onClose,
}: Props) {
  const t = useTranslations('connections.profiles')
  const validation = useTranslations('shared.validation')
  const client = useQueryClient()
  const [selection, setSelection] = useState(() =>
    services.length === 1 ? serviceKey(services[0]) : '',
  )
  const service = services.find((row) => serviceKey(row) === selection)
  const [label, setLabel] = useState('')
  const [extraScopes, setExtraScopes] = useState('')
  const [values, setValues] = useState<Record<string, unknown>>({})
  const setup = useConnectionSetup({ onConnected, canContinue, version })
  const { step, pending, issue } = setup
  const fields =
    step?.kind === 'form' ? step.fields.filter((field) => field.kind !== 'oauth_button') : []
  const errors = validateFields(fields, values, validation)
  const valid =
    issue !== 'stale' &&
    issue !== 'cancelled' &&
    (step?.kind === 'form'
      ? !Object.keys(errors).length
      : step || profile || (service && label.trim()))
  const reconnect = !!profile
  const action =
    step?.kind === 'active'
      ? 'check'
      : step?.kind === 'redirect'
        ? 'authorize'
        : step?.kind === 'form'
          ? 'complete'
          : reconnect
            ? 'reconnect'
            : 'start'

  function close() {
    if (step || pending) void refreshConnections(client)
    onClose()
  }

  function submit() {
    if (pending || !valid || canContinue?.() === false) return
    if (step?.kind === 'active') void setup.check(step.connection_id)
    else if (step?.kind === 'redirect') setup.authorize()
    else if (step?.kind === 'form') {
      void setup.complete(step.connection_id, values)
      setValues({})
    } else if (profile) {
      const scopes = extraScopes.trim() ? [...new Set(extraScopes.trim().split(/\s+/))] : undefined
      void setup.reconnect(profile.id, scopes)
    } else if (service) {
      void setup.start({
        provider_key: service.provider_key,
        definition_key: service.definition_key,
        label: label.trim(),
        ...(resource ? { resource } : {}),
      })
    }
  }

  return (
    <DialogShell
      open
      onOpenChange={(open) => {
        if (!open) close()
      }}
      size="md"
      height="auto"
    >
      <DialogShell.Header
        title={profile ? t('reconnectNamed', { label: profile.label }) : t('new')}
        description={profile ? t('reconnectDescription') : t('newDescription')}
      />
      <DialogShell.Body className="space-y-4">
        {!step && !profile && (
          <>
            <label className="block space-y-1 text-sm">
              <span>{t('service')}</span>
              <select
                className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm"
                value={selection}
                onChange={(event) => setSelection(event.target.value)}
                disabled={pending}
              >
                <option value="">{t('choose')}</option>
                {services.map((row) => (
                  <option key={serviceKey(row)} value={serviceKey(row)}>
                    {row.name} · {row.display_name}
                  </option>
                ))}
              </select>
            </label>
            <label className="block space-y-1 text-sm">
              <span>{t('label')}</span>
              <Input
                value={label}
                maxLength={80}
                disabled={pending}
                onChange={(event) => setLabel(event.target.value)}
                placeholder={t('labelHint')}
              />
            </label>
          </>
        )}
        {!step && profile && (
          <label className="block space-y-1 text-sm">
            <span>{t('extraScopes')}</span>
            <Input
              value={extraScopes}
              maxLength={1024}
              disabled={pending}
              onChange={(event) => setExtraScopes(event.target.value)}
            />
            <span className="text-xs text-muted-foreground">{t('extraScopesHint')}</span>
          </label>
        )}
        {step?.kind === 'form' && (
          <>
            <p className="text-sm font-medium">{profile?.label ?? label}</p>
            <DynamicFieldsForm
              fields={fields}
              value={values}
              onChange={setValues}
              errors={errors}
              disabled={pending}
            />
          </>
        )}
        {step?.kind === 'redirect' && (
          <p role="status" className="text-sm">
            {t(pending ? 'waiting' : 'loginPrompt')}
          </p>
        )}
        {issue && (
          <p role="alert" className="text-sm text-destructive">
            {t(`issue.${issue}`)}
          </p>
        )}
      </DialogShell.Body>
      <DialogShell.Footer>
        <Button variant="outline" onClick={close}>
          {t('cancel')}
        </Button>
        <Button disabled={pending || !valid} onClick={submit}>
          {t(action)}
        </Button>
      </DialogShell.Footer>
    </DialogShell>
  )
}
