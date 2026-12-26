'use client'

import { PermissionsLoadError } from '@/components/shared/permissions-load-error'
import { useState } from 'react'
import { useLocale } from 'next-intl'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { KeyRound, Pencil, Power, Trash2 } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { StatusChip } from '@/components/shared/status-chip'
import { DomainIconTile } from '@/components/shared/icon'
import { DialogShell } from '@/components/shared/dialog-shell'
import { DeleteConfirmInline } from '@/components/shared/delete-confirm-inline'
import { SharedKeyReplaceDialog } from '@/components/readiness/shared-key-replace-dialog'
import { ResourceShareButton } from '@/components/sharing/resource-share-button'
import { isSharedWithMe } from '@/components/sharing/share-permissions'
import { useApiErrorMessage } from '@/components/shared/api-error-state'
import { useSession } from '@/lib/auth/session'
import { isStaleVersionError } from '@/lib/hooks/use-organizations'
import { usePermissionCheck } from '@/lib/authz/use-permission'
import { useResourcePermissions } from '@/lib/hooks/use-resource-permissions'
import { CredentialAuditSection } from './credential-audit-section'
import {
  ConnectionUseNotice,
  connectionConflict,
} from '@/features/connections/connection-use-notice'
import { PersonalAccountBadge } from './personal-account-badge'
import { CredentialExpiryEditor } from './credential-expiry-field'
import { CredentialTestButton } from './credential-test-button'
import {
  useCredential,
  useCredentialTypes,
  useDeleteCredential,
  useUpdateCredential,
} from '@/lib/hooks/use-credentials'
import { useOAuthAuthorize, useOAuthCompletion } from '@/lib/hooks/use-oauth-completion'
import { formatDisplayDateTime } from '@/lib/utils/display-format'

interface Props {
  credentialId: string | null
  open: boolean
  onOpenChange: (open: boolean) => void
}

export function CredentialDetailDialog(props: Props) {
  return <CredentialDetailDialogInner key={props.credentialId ?? 'closed'} {...props} />
}

function CredentialDetailDialogInner({ credentialId, open, onOpenChange }: Props) {
  const locale = useLocale()

  const t = useTranslations('credentials.detail')
  const credentialCopy = useTranslations('credentials')
  const tc = useTranslations('common')
  const { data: credential, isLoading } = useCredential(credentialId)
  const { data: types } = useCredentialTypes()
  const permissions = useResourcePermissions('credential', [credentialId])
  const { permissionsOf } = permissions
  const can = usePermissionCheck()
  const { data: user } = useSession()
  const errorMessage = useApiErrorMessage()
  const update = useUpdateCredential()
  const remove = useDeleteCredential()
  const conflict = connectionConflict(remove.error)
  const oauth = useOAuthAuthorize()
  useOAuthCompletion({ credentialId, enabled: open, onCompleted: () => undefined })
  const [confirming, setConfirming] = useState(false)
  const [replacing, setReplacing] = useState(false)
  const source = {
    myPermissions: permissionsOf(credential?.id),
    ownerId: credential?.user_id ?? null,
    isSystem: credential?.is_system,
  }
  const shared = isSharedWithMe(credential?.user_id, user?.id)
  const canEdit = !!credential && can(source, 'can_edit') && !(shared && credential.personal)
  const canDelete = !!credential && can(source, 'can_delete')
  const type = types?.find((item) => item.key === credential?.definition_key)
  const canReplace = canEdit && !!type && !type.has_oauth
  const canReauthorize = !shared && (!types || !!type?.has_oauth)
  const replaceNotices = [
    shared ? t('replaceNotice.shared') : null,
    credential?.status === 'disabled' ? t('replaceNotice.disabled') : null,
  ].filter(Boolean)

  async function toggleStatus() {
    if (!credential) return
    const next = credential.status === 'disabled' ? 'active' : 'disabled'
    try {
      await update.mutateAsync({
        id: credential.id,
        version: credential.updated_at,
        data: { status: next },
      })
      toast.success(t('toast.statusChanged', { status: next }))
    } catch (e) {
      toast.error(
        isStaleVersionError(e)
          ? credentialCopy('staleVersion')
          : errorMessage(e, t('toast.updateFailed')),
      )
    }
  }

  async function handleDelete() {
    if (!credential) return
    try {
      await remove.mutateAsync(credential.id)
      toast.success(t('toast.deleted'))
      onOpenChange(false)
    } catch (e) {
      if (!connectionConflict(e)) toast.error(errorMessage(e, t('toast.deleteFailed')))
    }
  }

  async function handleOAuth() {
    if (!credential) return
    const result = await oauth.authorize(credential.id)
    if (result !== 'started') toast.error(t('toast.oauthStartFailed'))
  }

  return (
    <DialogShell open={open} onOpenChange={onOpenChange} size="lg">
      {isLoading || !credential ? (
        <>
          <DialogShell.Header title={t('loading')} />
          <DialogShell.Body>
            <Skeleton className="h-32 w-full rounded-lg" />
            <Skeleton className="h-40 w-full rounded-lg" />
          </DialogShell.Body>
          <DialogShell.Footer>
            <Button variant="outline" onClick={() => onOpenChange(false)}>
              {tc('close')}
            </Button>
          </DialogShell.Footer>
        </>
      ) : (
        <>
          <DialogShell.Header
            icon={
              <DomainIconTile
                iconId={credential.definition_key}
                fallback="credential"
                className="size-9"
                iconClassName="size-5"
              />
            }
            title={credential.name}
            description={credential.definition_key}
            actions={
              <>
                <PersonalAccountBadge personal={credential.personal} />
                <StatusChip variant={credential.status} />
              </>
            }
          />
          <DialogShell.Body>
            <PermissionsLoadError
              error={permissions.error}
              onRetry={() => void permissions.refetch()}
            />
            {canEdit ? (
              <div className="flex flex-wrap gap-2">
                <CredentialTestButton credentialId={credential.id} />
                {canReplace ? (
                  <Button variant="outline" size="sm" onClick={() => setReplacing(true)}>
                    <Pencil className="size-3.5" />
                    {t('replaceValues')}
                  </Button>
                ) : null}
                <Button variant="outline" size="sm" onClick={toggleStatus}>
                  <Power className="size-3.5" />
                  {credential.status === 'disabled' ? t('enable') : t('disable')}
                </Button>
                {canReauthorize ? (
                  <Button variant="outline" size="sm" onClick={handleOAuth}>
                    <KeyRound className="size-3.5" />
                    {t('reauthorize')}
                  </Button>
                ) : null}
              </div>
            ) : (
              <p className="text-xs text-muted-foreground">{t('sharedMetadataOnly')}</p>
            )}

            {type && !type.has_oauth ? (
              <CredentialExpiryEditor
                key={credential.id + credential.updated_at}
                expiresOn={credential.expires_on}
                save={
                  canEdit
                    ? (expires_on) =>
                        update.mutateAsync({
                          id: credential.id,
                          version: credential.updated_at,
                          data: { expires_on },
                        })
                    : undefined
                }
              />
            ) : null}
            <div className="space-y-2 text-xs">
              <Row label={t('rows.id')} value={credential.id} mono />
              <Row label={t('rows.keyId')} value={credential.key_id} mono />
              <Row
                label={t('rows.created')}
                value={formatDisplayDateTime(credential.created_at, { locale })}
              />
              <Row
                label={t('rows.lastUsed')}
                value={
                  credential.last_used_at
                    ? formatDisplayDateTime(credential.last_used_at, { locale })
                    : '—'
                }
              />
              <Row
                label={t('rows.lastTested')}
                value={
                  credential.last_tested_at
                    ? formatDisplayDateTime(credential.last_tested_at, { locale })
                    : '—'
                }
              />
              <Row
                label={t('rows.storedFields')}
                value={credential.field_keys.join(', ') || '—'}
                mono
              />
            </div>

            {canEdit ? <CredentialAuditSection credentialId={credential.id} /> : null}
            {canReplace && replacing ? (
              <SharedKeyReplaceDialog
                open
                purpose="edit"
                requireStoredSecrets={shared}
                credentialId={credential.id}
                resourceName={credential.name}
                notice={replaceNotices.join(' ')}
                onOpenChange={setReplacing}
              />
            ) : null}
          </DialogShell.Body>
          <DialogShell.Footer>
            {!canDelete ? (
              <span className="mr-auto" />
            ) : confirming ? (
              <div className="flex-1">
                {conflict && <ConnectionUseNotice {...conflict} />}
                <DeleteConfirmInline
                  entity={t('entity')}
                  onCancel={() => setConfirming(false)}
                  onConfirm={handleDelete}
                  pending={remove.isPending}
                />
              </div>
            ) : (
              <Button
                variant="ghost"
                size="sm"
                className="mr-auto text-status-danger-text hover:bg-status-danger-bg hover:text-status-danger-text"
                onClick={() => setConfirming(true)}
              >
                <Trash2 className="size-3.5" />
                {t('delete')}
              </Button>
            )}
            {credential.is_system || credential.personal ? null : (
              <ResourceShareButton
                resourceType="credential"
                resourceId={credential.id}
                resourceName={credential.name}
                ownerId={credential.user_id}
                myPermissions={permissionsOf(credential.id)}
              />
            )}
            <Button variant="outline" onClick={() => onOpenChange(false)}>
              {tc('close')}
            </Button>
          </DialogShell.Footer>
        </>
      )}
    </DialogShell>
  )
}

function Row({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <div className="flex items-start justify-between gap-2">
      <span className="text-muted-foreground">{label}</span>
      <span className={mono ? 'text-right font-mono text-xs break-all' : 'text-right'}>
        {value}
      </span>
    </div>
  )
}
