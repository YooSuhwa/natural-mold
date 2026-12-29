'use client'

import { useMemo, useState, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'
import { KeyRoundIcon } from 'lucide-react'
import { toast } from 'sonner'

import { DeleteConfirmDialog } from '@/components/shared/delete-confirm-dialog'
import { DialogShell } from '@/components/shared/dialog-shell'
import { DynamicFieldsForm, validateFields } from '@/components/shared/dynamic-fields-form'
import { FormFooter } from '@/components/shared/form-footer'
import {
  canRetryCredentialUpdate,
  missingCredentialSecrets,
  useCredential,
  useCredentialTypes,
  useUpdateCredential,
} from '@/lib/hooks/use-credentials'
import { isStaleVersionError } from '@/lib/hooks/use-organizations'
import type { FieldDef } from '@/lib/types/credential'

function isSecret(field: FieldDef): boolean {
  return field.kind === 'password' || field.type_options?.password === true
}

function isFilled(value: unknown): boolean {
  return value !== undefined && value !== null && value !== ''
}

interface SharedKeyReplaceDialogProps {
  readonly open: boolean
  readonly onOpenChange: (open: boolean) => void
  readonly credentialId: string
  readonly resourceName: string
  readonly purpose?: 'reconnect' | 'edit'
  readonly requireStoredSecrets?: boolean
  readonly notice?: ReactNode
  readonly canContinue?: () => boolean
  readonly onReplaced?: () => void
}

export function SharedKeyReplaceDialog({
  open,
  onOpenChange,
  credentialId,
  resourceName,
  purpose = 'reconnect',
  requireStoredSecrets = false,
  notice,
  canContinue,
  onReplaced,
}: SharedKeyReplaceDialogProps) {
  const t = useTranslations(purpose === 'edit' ? 'credentials.replace' : 'readiness.binding')
  const tValidation = useTranslations('shared.validation')
  const { data: credential, isError: credentialFailed, refetch } = useCredential(credentialId)
  const { data: definitions, isError: definitionsFailed } = useCredentialTypes()
  const update = useUpdateCredential()
  const [data, setData] = useState<Record<string, unknown>>({})
  const [confirming, setConfirming] = useState(false)
  const [version, setVersion] = useState<string | null>(null)
  const credentialCopy = useTranslations('credentials')

  const definition = useMemo(
    () => definitions?.find((d) => d.key === credential?.definition_key) ?? null,
    [definitions, credential?.definition_key],
  )
  const unavailable =
    credentialFailed || definitionsFailed || (!!credential && !!definitions && !definition)
  const fields = useMemo(() => {
    const declared = definition?.properties ?? []
    const stored = requireStoredSecrets ? (credential?.field_keys ?? []) : []
    const undeclared = stored
      .filter((name) => !declared.some((field) => field.name === name))
      .map((name): FieldDef => ({ name, display_name: name, kind: 'password' }))
    return [...declared, ...undeclared].map((field) =>
      isSecret(field)
        ? { ...field, required: field.required || stored.includes(field.name) }
        : { ...field, required: false, placeholder: null },
    )
  }, [definition, credential?.field_keys, requireStoredSecrets])
  const errors = useMemo(
    () => (definition ? validateFields(fields, data, tValidation) : {}),
    [definition, fields, data, tValidation],
  )
  const changed = Object.fromEntries(Object.entries(data).filter(([, value]) => isFilled(value)))
  const hasChanges = Object.keys(changed).length > 0
  const canSubmit =
    definition !== null &&
    Object.keys(errors).length === 0 &&
    (hasChanges || purpose === 'reconnect')
  const refused = credential?.status === 'auth_needed' || credential?.status === 'expired'

  function reportFailure(error: unknown) {
    if (isStaleVersionError(error)) {
      toast.error(credentialCopy('staleVersion'))
      onOpenChange(false)
      return
    }
    const missing = purpose === 'edit' ? missingCredentialSecrets(error) : []
    if (missing.length === 0) {
      toast.error(t(canRetryCredentialUpdate(error) ? 'replaceFailed' : 'replaceUnavailable'))
      return
    }
    const labels = missing.map(
      (name) => fields.find((field) => field.name === name)?.display_name ?? name,
    )
    toast.error(t('replaceSecretsRequired', { fields: labels.join(', ') }))
    void refetch()
  }

  async function replace() {
    setConfirming(false)
    if (!credential || canContinue?.() === false) return
    try {
      await update.mutateAsync({
        id: credentialId,
        version: version ?? credential.updated_at,
        data: {
          ...(hasChanges ? { data: changed, merge_data: true } : {}),
          ...(purpose === 'reconnect' || refused ? { status: 'active' } : {}),
        },
      })
    } catch (error) {
      if (canContinue?.() !== false) reportFailure(error)
      return
    }
    if (canContinue?.() === false) return
    toast.success(t('replaced'))
    onOpenChange(false)
    onReplaced?.()
  }

  return (
    <>
      <DialogShell
        open={open}
        onOpenChange={onOpenChange}
        size="sm"
        height={purpose === 'edit' ? 'compact' : 'auto'}
      >
        <DialogShell.Header
          icon={<KeyRoundIcon className="size-5" />}
          title={t('replaceTitle', { name: resourceName })}
          description={t('replaceDescription')}
        />
        <DialogShell.Body className="space-y-4">
          {definition ? (
            <>
              {notice ? (
                <p role="note" className="text-xs text-muted-foreground break-keep">
                  {notice}
                </p>
              ) : null}
              {fields.some((field) => !isSecret(field)) ? (
                <p className="text-xs text-muted-foreground break-keep">{t('replaceKeepHint')}</p>
              ) : null}
              <DynamicFieldsForm
                fields={fields}
                value={data}
                onChange={(next) => {
                  if (credential) setVersion((value) => value ?? credential.updated_at)
                  setData(next)
                }}
                errors={errors}
                disabled={update.isPending}
              />
            </>
          ) : (
            <p role={unavailable ? 'alert' : 'status'} className="text-sm text-muted-foreground">
              {t(unavailable ? 'replaceUnavailable' : 'loading')}
            </p>
          )}
        </DialogShell.Body>
        <DialogShell.Footer>
          <FormFooter
            onCancel={() => onOpenChange(false)}
            onSubmit={() => {
              if (canSubmit && credential && canContinue?.() !== false) {
                setVersion((value) => value ?? credential.updated_at)
                setConfirming(true)
              }
            }}
            submitLabel={t('replaceSave')}
            pending={update.isPending}
            disabled={!canSubmit}
          />
        </DialogShell.Footer>
      </DialogShell>
      <DeleteConfirmDialog
        destructive={false}
        open={confirming}
        onOpenChange={setConfirming}
        title={t('replaceConfirmTitle')}
        description={t('replaceConfirmBody')}
        confirmLabel={t('replaceConfirmAction')}
        isPending={update.isPending}
        onConfirm={() => void replace()}
      />
    </>
  )
}
