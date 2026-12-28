'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { isStaleConnection, useConnectionChanges } from '@/lib/hooks/use-connections'
import { useBindCredential } from '@/lib/hooks/use-readiness'
import type { Connection, ConnectionUpdate, ConnectionUse } from '@/lib/types/connections'
import { ConnectionUseNotice, connectionConflict } from './connection-use-notice'

interface Props {
  profile: Connection
  available: boolean
  resources: ConnectionUse[]
  onReconnect: () => void
}

export function AccountRow({ profile, available, resources, onReconnect }: Props) {
  const t = useTranslations('connections.profiles')
  const { update, remove, unbind } = useConnectionChanges()
  const bind = useBindCredential()
  const [renaming, setRenaming] = useState(false)
  const [editVersion, setEditVersion] = useState(profile.version)
  const [confirmationVersion, setConfirmationVersion] = useState(profile.version)
  const [draft, setDraft] = useState('')
  const [resourceKey, setResourceKey] = useState('')
  const [disconnect, setDisconnect] = useState<'account' | ConnectionUse | null>(null)
  const { id, label, status, account_hint: hint, used_by: uses } = profile
  const local = profile.provider_key === 'moldy'
  const pending = remove.isPending || update.isPending || unbind.isPending || bind.isPending
  const conflict = connectionConflict(remove.error)
  const canUse = available && status === 'active'

  const linked = new Set(uses.map((use) => use.resource_type + use.resource_id))
  const remaining = resources.filter((use) => !linked.has(use.resource_type + use.resource_id))
  const target = remaining.find((use) => resourceKey === use.resource_type + use.resource_id)
  function failure(error: unknown) {
    if (isStaleConnection(error)) {
      setRenaming(false)
      setDisconnect(null)
      toast.error(t('issue.stale'))
    } else toast.error(t('saveFailed'))
  }

  function requestDisconnect(target: 'account' | ConnectionUse) {
    setConfirmationVersion(profile.version)
    setDisconnect(target)
  }

  function assign(use: ConnectionUse, isDefault: boolean) {
    bind.mutate(
      {
        resourceType: use.resource_type,
        resourceId: use.resource_id,
        profileId: id,
        version: profile.version,
        isDefault,
      },
      {
        onSuccess: () => {
          setResourceKey('')
          toast.success(t('saved'))
        },
        onError: failure,
      },
    )
  }

  function save(changes: ConnectionUpdate) {
    update.mutate(
      { id, changes, version: changes.label !== undefined ? editVersion : profile.version },
      {
        onSuccess: () => {
          setRenaming(false)
          toast.success(t('saved'))
        },
        onError: failure,
      },
    )
  }

  async function confirm() {
    if (!disconnect || pending) return
    if (disconnect !== 'account') {
      unbind.mutate(
        { id, use: disconnect, version: confirmationVersion },
        {
          onSuccess: () => {
            setDisconnect(null)
            remove.reset()
            toast.success(t('unlinked'))
          },
          onError: failure,
        },
      )
      return
    }
    try {
      const { revoked_upstream: outcome } = await remove.mutateAsync({
        id,
        version: confirmationVersion,
      })
      if (outcome === true) toast.success(t(local ? 'disconnected' : 'revoked'))
      else if (status === 'pending') toast.success(t('disconnected'))
      else {
        const left = outcome === false ? 'revokeFailed' : 'unsupported'
        toast.warning(t(local ? 'credentialLeft' : left), { duration: 10000 })
      }
    } catch (error) {
      if (!connectionConflict(error)) failure(error)
    } finally {
      setDisconnect(null)
    }
  }

  return (
    <li className="space-y-3 py-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <p className="break-words text-sm font-medium">{label}</p>
          {hint && <p className="break-words text-xs text-muted-foreground">{hint}</p>}
        </div>
        <span className="text-xs text-muted-foreground">
          {t(available ? `status.${status}` : 'disabled')}
          {!local && profile.is_default && <> · {t('default')}</>}
        </span>
      </div>
      {uses.length > 0 && (
        <ul className="space-y-2">
          {uses.map((item) => {
            const name = item.resource_name || item.resource_id
            return (
              <li
                key={item.resource_type + item.resource_id}
                className="flex flex-wrap items-center gap-2"
              >
                <span className="min-w-0 flex-1 break-words text-sm">
                  {t(item.resource_type)} · {name}
                </span>
                {item.is_default ? (
                  <span className="text-xs text-muted-foreground">{t('default')}</span>
                ) : (
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={pending || !canUse}
                    aria-label={t('defaultForTool', { name, label })}
                    onClick={() => assign(item, true)}
                  >
                    {t('setDefault')}
                  </Button>
                )}
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={pending}
                  aria-label={t('unlinkNamed', { name, label })}
                  onClick={() => requestDisconnect(item)}
                >
                  {t('unlink')}
                </Button>
              </li>
            )
          })}
        </ul>
      )}
      {local && canUse && remaining.length > 0 && (
        <div className="flex flex-wrap gap-2">
          <select
            className="h-9 min-w-32 flex-1 rounded-md border border-input bg-background px-2 text-sm"
            aria-label={t('chooseTool', { label })}
            disabled={pending}
            value={target ? resourceKey : ''}
            onChange={(event) => setResourceKey(event.target.value)}
          >
            <option value="">{t('toolPlaceholder')}</option>
            {remaining.map((use) => (
              <option
                key={use.resource_type + use.resource_id}
                value={use.resource_type + use.resource_id}
              >
                {use.resource_name || use.resource_id}
              </option>
            ))}
          </select>
          <Button
            size="sm"
            variant="outline"
            disabled={!target || pending}
            onClick={() => {
              if (target) assign(target, false)
            }}
          >
            {t('addToTool')}
          </Button>
        </div>
      )}
      {renaming ? (
        <div className="flex flex-wrap items-center gap-2">
          <Input
            className="min-w-32 flex-1"
            aria-label={t('label')}
            maxLength={80}
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            disabled={pending}
          />
          <Button
            size="sm"
            disabled={pending || !draft.trim() || draft.trim() === label}
            onClick={() => save({ label: draft.trim() })}
          >
            {t('saveName')}
          </Button>
          <Button size="sm" variant="outline" disabled={pending} onClick={() => setRenaming(false)}>
            {t('cancel')}
          </Button>
        </div>
      ) : (
        <div className="flex flex-wrap gap-2">
          {!local && !profile.is_default && canUse && (
            <Button
              size="sm"
              variant="outline"
              disabled={pending}
              aria-label={t('defaultNamed', { label })}
              onClick={() => save({ is_default: true })}
            >
              {t('setDefault')}
            </Button>
          )}
          <Button
            size="sm"
            variant="outline"
            disabled={pending}
            aria-label={t('renameNamed', { label })}
            onClick={() => {
              setEditVersion(profile.version)
              setDraft(label)
              setRenaming(true)
              setDisconnect(null)
            }}
          >
            {t('rename')}
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={pending || !available}
            aria-label={t('reconnectNamed', { label })}
            onClick={onReconnect}
          >
            {t('reconnect')}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            disabled={pending}
            aria-label={t('disconnectNamed', { label })}
            onClick={() => requestDisconnect('account')}
          >
            {t('disconnect')}
          </Button>
        </div>
      )}
      {disconnect && (
        <div className="space-y-2 rounded-md bg-muted p-3">
          <p className="text-sm break-keep">
            {disconnect === 'account'
              ? t(local ? 'disconnectLocal' : 'disconnectPrompt', { label })
              : t('unlinkPrompt', {
                  label,
                  name: disconnect.resource_name || disconnect.resource_id,
                })}
          </p>
          <div className="flex gap-2">
            <Button size="sm" variant="destructive" disabled={pending} onClick={confirm}>
              {t(disconnect === 'account' ? 'confirmDisconnect' : 'confirmUnlink')}
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={pending}
              onClick={() => setDisconnect(null)}
            >
              {t('cancel')}
            </Button>
          </div>
        </div>
      )}
      {conflict && <ConnectionUseNotice {...conflict} />}
    </li>
  )
}
