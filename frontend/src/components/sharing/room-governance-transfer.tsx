'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { DialogShell } from '@/components/shared/dialog-shell'
import { Button } from '@/components/ui/button'
import { useTransferOwnership } from '@/lib/hooks/use-resource-sharing'

import { PrincipalPicker } from './principal-picker'
import type { ShareSubject } from './share-backend'
import { shareErrorMessage } from './share-error'

interface RoomGovernanceTransferProps {
  roomId: string
  onTransferred?: () => void
}

export function RoomGovernanceTransfer({ roomId, onTransferred }: RoomGovernanceTransferProps) {
  const t = useTranslations('sharing.transfer')
  const [open, setOpen] = useState(false)

  return (
    <>
      <Button type="button" variant="outline" size="sm" onClick={() => setOpen(true)}>
        {t('toggle')}
      </Button>
      <DialogShell open={open} onOpenChange={setOpen} size="md" height="auto">
        <DialogShell.Header title={t('toggle')} description={t('description')} />
        {open ? (
          <TransferForm
            key={roomId}
            roomId={roomId}
            onClose={() => setOpen(false)}
            onTransferred={onTransferred}
          />
        ) : null}
      </DialogShell>
    </>
  )
}

function TransferForm({
  roomId,
  onClose,
  onTransferred,
}: RoomGovernanceTransferProps & { onClose: () => void }) {
  const t = useTranslations('sharing')
  const transfer = useTransferOwnership('room', roomId)
  const [recipient, setRecipient] = useState<ShareSubject | null>(null)

  function confirm() {
    if (!recipient || transfer.isPending) return
    transfer.mutate(
      { new_owner_id: recipient.id, keep_manager: false },
      {
        onSuccess: () => {
          toast.success(t('transfer.done', { name: recipient.displayName }))
          onClose()
          onTransferred?.()
        },
      },
    )
  }

  return (
    <>
      <DialogShell.Body>
        {recipient ? (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="break-words text-sm" aria-live="polite">
              {t('transfer.confirmRoomTitle', { name: recipient.displayName })}
            </p>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={transfer.isPending}
              onClick={() => {
                transfer.reset()
                setRecipient(null)
              }}
            >
              {t('transfer.change')}
            </Button>
          </div>
        ) : (
          <PrincipalPicker
            types={['user']}
            freshSearch
            label={t('transfer.newOwner')}
            onPick={setRecipient}
          />
        )}
        {transfer.isError ? (
          <p role="alert" className="text-sm text-status-danger">
            {shareErrorMessage(transfer.error, t)}
          </p>
        ) : null}
      </DialogShell.Body>
      <DialogShell.Footer>
        <Button type="button" variant="outline" onClick={onClose}>
          {t('transferDialog.cancel')}
        </Button>
        <Button
          type="button"
          variant="destructive"
          disabled={!recipient || transfer.isPending}
          onClick={confirm}
        >
          {t('transfer.submit')}
        </Button>
      </DialogShell.Footer>
    </>
  )
}
