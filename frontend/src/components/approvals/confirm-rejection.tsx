'use client'

import { useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'

interface Props {
  label: string
  subject: string
  busy: boolean
  onConfirm: (reason?: string) => void
  endRun?: boolean
  reason?: { value: string; onChange: (value: string) => void }
  roomAction?: boolean
}

export function ConfirmRejection({
  label,
  subject,
  busy,
  onConfirm,
  endRun = false,
  reason,
  roomAction = false,
}: Props) {
  const [open, setOpen] = useState(false)
  const cancel = useRef<HTMLButtonElement>(null)
  const approval = useTranslations('chat.approval')
  function change(next: boolean) {
    setOpen(next)
    if (!next) reason?.onChange('')
  }
  return (
    <AlertDialog open={open} onOpenChange={change}>
      <AlertDialogTrigger
        data-room-action={roomAction ? 'inline-room-reject' : undefined}
        disabled={busy}
        render={<Button size="sm" variant="outline" />}
      >
        {label}
      </AlertDialogTrigger>
      <AlertDialogContent initialFocus={cancel} className="max-h-dvh overflow-y-auto wrap-anywhere">
        <AlertDialogHeader>
          <AlertDialogTitle>{approval(endRun ? 'confirmEnd' : 'confirmReject')}</AlertDialogTitle>
          <AlertDialogDescription className="min-w-0 whitespace-pre-line break-keep">
            {subject}
          </AlertDialogDescription>
        </AlertDialogHeader>
        {reason && (
          <Textarea
            rows={2}
            value={reason.value}
            maxLength={2000}
            disabled={busy}
            aria-label={approval('rejectReasonLabel')}
            placeholder={approval('rejectReasonPlaceholder')}
            onChange={(event) => reason.onChange(event.target.value)}
          />
        )}
        <AlertDialogFooter>
          <AlertDialogCancel ref={cancel}>{approval('approvalCancel')}</AlertDialogCancel>
          <AlertDialogAction
            variant="destructive"
            disabled={busy}
            onClick={() => {
              change(false)
              onConfirm(reason?.value.trim() || undefined)
            }}
          >
            {endRun ? approval('endNow') : approval('rejectConfirm')}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
