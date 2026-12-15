'use client'

import { useMemo, useState, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'
import { KeyRoundIcon } from 'lucide-react'
import { toast } from 'sonner'

import { DeleteConfirmDialog } from '@/components/shared/delete-confirm-dialog'
import { DialogShell } from '@/components/shared/dialog-shell'
import { DynamicFieldsForm, validateFields } from '@/components/shared/dynamic-fields-form'
import { FormFooter } from '@/components/shared/form-footer'
import { useCredential, useCredentialTypes, useUpdateCredential } from '@/lib/hooks/use-credentials'
import type { FieldDef } from '@/lib/types/credential'

interface SharedKeyReplaceDialogProps {
  readonly open: boolean
  readonly onOpenChange: (open: boolean) => void
  readonly credentialId: string
  readonly resourceName: string
  readonly notice?: ReactNode
  readonly canContinue?: () => boolean
  readonly onReplaced: () => void
}

export function SharedKeyReplaceDialog({
  open,
  onOpenChange,
  credentialId,
  resourceName,
  notice,
  canContinue,
  onReplaced,
}: SharedKeyReplaceDialogProps) {
  const t = useTranslations('readiness.binding')
  const tValidation = useTranslations('shared.validation')
  const { data: credential, isError: credentialFailed } = useCredential(credentialId)
  const { data: definitions } = useCredentialTypes()
  const update = useUpdateCredential()
  const [data, setData] = useState<Record<string, unknown>>({})
  const [confirming, setConfirming] = useState(false)

  const definition = useMemo(
    () => definitions?.find((d) => d.key === credential?.definition_key) ?? null,
    [definitions, credential?.definition_key],
  )
  const fields = useMemo(() => (definition?.properties ?? []) as FieldDef[], [definition])
  const errors = useMemo(
    () => (definition ? validateFields(fields, data, tValidation) : {}),
    [definition, fields, data, tValidation],
  )
  const canSubmit = definition !== null && Object.keys(errors).length === 0

  async function replace() {
    setConfirming(false)
    if (canContinue?.() === false) return
    try {
      await update.mutateAsync({ id: credentialId, data: { data, status: 'active' } })
    } catch {
      if (canContinue?.() !== false) toast.error(t('replaceFailed'))
      return
    }
    if (canContinue?.() === false) return
    toast.success(t('replaced'))
    onOpenChange(false)
    onReplaced()
  }

  return (
    <>
      <DialogShell open={open} onOpenChange={onOpenChange} size="sm" height="auto">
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
              <DynamicFieldsForm
                fields={fields}
                value={data}
                onChange={setData}
                errors={errors}
                disabled={update.isPending}
              />
            </>
          ) : (
            <p
              role={credentialFailed ? 'alert' : 'status'}
              className="text-sm text-muted-foreground"
            >
              {t(credentialFailed ? 'replaceUnavailable' : 'loading')}
            </p>
          )}
        </DialogShell.Body>
        <DialogShell.Footer>
          <FormFooter
            onCancel={() => onOpenChange(false)}
            onSubmit={() => {
              if (canSubmit && canContinue?.() !== false) setConfirming(true)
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
