'use client'

import { useConfirmDialog } from '@/components/shared/confirm-dialog'
import { useEffect, useMemo, useState } from 'react'
import { useRouter } from 'next/navigation'
import { useTranslations } from 'next-intl'
import { Plus, Shield, Trash2 } from 'lucide-react'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { PageHeader } from '@/components/shared/page-header'
import { DomainIcon } from '@/components/shared/icon'
import { EmptyState } from '@/components/shared/empty-state'
import { StatusChip } from '@/components/shared/status-chip'
import { CredentialExpiryEditor } from '@/components/credential/credential-expiry-field'
import { CredentialCreateModal } from '@/components/credential/credential-create-modal'
import {
  ConnectionUseNotice,
  connectionConflict,
} from '@/features/connections/connection-use-notice'
import { useSession } from '@/lib/auth/session'
import {
  useCredentialTypes,
  useDeleteSystemCredential,
  useUpdateSystemCredential,
  useSystemCredentials,
} from '@/lib/hooks/use-credentials'
import { SettingsShell } from '../_components/settings-shell'
import { AccountMailPanel } from './account-mail-panel'

export default function SystemCredentialsPage() {
  const t = useTranslations('systemCredentials')
  const router = useRouter()
  const { data: user, isPending } = useSession()
  const denied = !isPending && !!user && !user.is_super_user

  useEffect(() => {
    if (denied) router.replace('/')
  }, [denied, router])

  if (isPending || denied) {
    return (
      <SettingsShell>
        <p className="text-sm text-muted-foreground">{t('loading')}</p>
      </SettingsShell>
    )
  }

  return (
    <SettingsShell>
      <SystemCredentialsPageInner />
    </SettingsShell>
  )
}

function SystemCredentialsPageInner() {
  const t = useTranslations('systemCredentials')
  const { data: credentials, isLoading } = useSystemCredentials()
  const { data: definitions } = useCredentialTypes()
  const { ask, dialog } = useConfirmDialog()
  const tc = useTranslations('common')
  const update = useUpdateSystemCredential()
  const deleteCred = useDeleteSystemCredential()
  const conflict = connectionConflict(deleteCred.error)
  const [createOpen, setCreateOpen] = useState(false)

  const definitionLabels = useMemo(() => {
    const map = new Map<string, string>()
    definitions?.forEach((d) => map.set(d.key, d.display_name))
    return map
  }, [definitions])

  async function handleDelete(id: string, name: string) {
    if (deleteCred.isPending || !(await ask(t('confirmDelete', { name }), tc('delete')))) return
    try {
      await deleteCred.mutateAsync(id)
      toast.success(t('toast.deleted'))
    } catch (e) {
      if (!connectionConflict(e))
        toast.error(e instanceof Error ? e.message : t('toast.deleteFailed'))
    }
  }

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title={t('title')}
        description={t('description')}
        action={
          <Button onClick={() => setCreateOpen(true)}>
            <Plus className="size-4" />
            {t('add')}
          </Button>
        }
      />

      <div className="moldy-status-surface moldy-status-warn rounded-lg p-3 text-xs">
        <p className="flex items-center gap-2 font-medium">
          <Shield className="size-3.5" />
          {t('operatorOnly.title')}
        </p>
        <p className="moldy-status-muted-text mt-1">{t('operatorOnly.description')}</p>
      </div>

      {dialog}
      <AccountMailPanel />

      {isLoading ? (
        <p className="text-sm text-muted-foreground">{t('loading')}</p>
      ) : !credentials || credentials.length === 0 ? (
        <EmptyState
          icon={<Shield className="size-8" />}
          title={t('empty.title')}
          description={t('empty.description')}
          action={
            <Button onClick={() => setCreateOpen(true)}>
              <Plus className="size-4" />
              {t('add')}
            </Button>
          }
        />
      ) : (
        <ul className="space-y-2">
          {credentials.map((c) => (
            <li
              key={c.id}
              className="flex flex-wrap items-center gap-3 rounded-lg border bg-card p-3"
            >
              <DomainIcon iconId={c.definition_key} className="size-5" />
              <div className="min-w-0 flex-1">
                <p className="truncate text-sm font-medium">{c.name}</p>
                <p className="truncate text-xs text-muted-foreground">
                  {definitionLabels.get(c.definition_key) ?? c.definition_key}
                  {' · '}
                  {t('fieldCount', { count: c.field_keys.length })}
                </p>
                {definitions?.some(
                  (definition) => definition.key === c.definition_key && !definition.has_oauth,
                ) ? (
                  <CredentialExpiryEditor
                    key={c.id + c.updated_at}
                    expiresOn={c.expires_on}
                    save={(expires_on) =>
                      update.mutateAsync({ id: c.id, version: c.updated_at, data: { expires_on } })
                    }
                  />
                ) : null}
              </div>
              <StatusChip variant={c.status} />
              <Button
                variant="ghost"
                size="sm"
                onClick={() => handleDelete(c.id, c.name)}
                disabled={deleteCred.isPending}
                aria-label={t('deleteNamed', { name: c.name })}
              >
                <Trash2 className="size-4" />
              </Button>
              {deleteCred.variables === c.id && conflict && (
                <div className="basis-full">
                  <ConnectionUseNotice {...conflict} />
                </div>
              )}
            </li>
          ))}
        </ul>
      )}

      <CredentialCreateModal open={createOpen} onOpenChange={setCreateOpen} mode="system" />
    </div>
  )
}
