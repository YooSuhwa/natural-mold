'use client'

import { useRef, useState, type ReactNode } from 'react'
import {
  AlertDialog,
  AlertDialogContent,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogAction,
  AlertDialogCancel,
} from '@/components/ui/alert-dialog'
import { FormFieldShell } from '@/components/shared/form-field-shell'
import { Input } from '@/components/ui/input'
import { useTranslations } from 'next-intl'

interface DeleteConfirmDialogProps {
  destructive?: boolean
  open: boolean
  onOpenChange: (open: boolean) => void
  title: string
  description?: ReactNode
  onConfirm: (typed?: string) => void
  isPending?: boolean
  cancelLabel?: string
  confirmLabel?: string
  confirmText?: string
  confirmTextLabel?: string
  error?: string | null
}

export function DeleteConfirmDialog({
  destructive = true,
  open,
  onOpenChange,
  title,
  description,
  onConfirm,
  isPending,
  cancelLabel,
  confirmLabel,
  confirmText,
  confirmTextLabel,
  error,
}: DeleteConfirmDialogProps) {
  const cancelRef = useRef<HTMLButtonElement>(null)
  const t = useTranslations('common')
  const resolvedCancelLabel = cancelLabel ?? t('cancel')
  const resolvedConfirmLabel = confirmLabel ?? t('delete')
  return (
    <AlertDialog open={open} onOpenChange={onOpenChange}>
      <AlertDialogContent
        initialFocus={cancelRef}
        className="max-h-dvh overflow-y-auto wrap-anywhere"
      >
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          {description && (
            <AlertDialogDescription className="whitespace-pre-line">
              {description}
            </AlertDialogDescription>
          )}
        </AlertDialogHeader>
        <ConfirmTextFooter
          destructive={destructive}
          cancelRef={cancelRef}
          key={open ? 'open' : 'closed'}
          onConfirm={onConfirm}
          isPending={isPending}
          cancelLabel={resolvedCancelLabel}
          confirmLabel={resolvedConfirmLabel}
          confirmText={confirmText}
          confirmTextLabel={confirmTextLabel}
          error={error}
        />
      </AlertDialogContent>
    </AlertDialog>
  )
}

interface ConfirmTextFooterProps {
  destructive: boolean
  cancelRef: React.RefObject<HTMLButtonElement | null>
  onConfirm: (typed?: string) => void
  isPending?: boolean
  cancelLabel: string
  confirmLabel: string
  confirmText?: string
  confirmTextLabel?: string
  error?: string | null
}

function ConfirmTextFooter({
  destructive,
  cancelRef,
  onConfirm,
  isPending,
  cancelLabel,
  confirmLabel,
  confirmText,
  confirmTextLabel,
  error,
}: ConfirmTextFooterProps) {
  const [typed, setTyped] = useState('')
  const matches = confirmText === undefined || typed === confirmText
  return (
    <>
      {confirmText !== undefined ? (
        <FormFieldShell id="delete-confirm-text" label={confirmTextLabel ?? ''} error={error}>
          <Input
            id="delete-confirm-text"
            value={typed}
            autoComplete="off"
            spellCheck={false}
            onChange={(event) => setTyped(event.target.value)}
          />
        </FormFieldShell>
      ) : error ? (
        <p role="alert" className="text-sm text-status-danger">
          {error}
        </p>
      ) : null}
      <AlertDialogFooter>
        <AlertDialogCancel ref={cancelRef}>{cancelLabel}</AlertDialogCancel>
        <AlertDialogAction
          variant={destructive ? 'destructive' : 'default'}
          onClick={() => (confirmText === undefined ? onConfirm() : onConfirm(typed))}
          disabled={isPending || !matches}
        >
          {confirmLabel}
        </AlertDialogAction>
      </AlertDialogFooter>
    </>
  )
}
