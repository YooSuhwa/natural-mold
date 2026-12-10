'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { useRouter } from 'next/navigation'
import { ArchiveIcon, ArchiveRestoreIcon, Trash2Icon } from 'lucide-react'
import { toast } from 'sonner'

import { useApiErrorMessage } from '@/components/shared/api-error-state'
import { DeleteConfirmDialog } from '@/components/shared/delete-confirm-dialog'
import { Button } from '@/components/ui/button'
import { useArchiveRoom, useDeleteRoom, useRestoreRoom } from '@/lib/hooks/use-rooms'

interface RoomLifecycleProps {
  roomId: string
  archived: boolean
  permissions: readonly string[]
}

export function RoomLifecycleActions({ roomId, archived, permissions }: RoomLifecycleProps) {
  const t = useTranslations('roomDetail')
  const errorMessage = useApiErrorMessage()
  const router = useRouter()
  const [confirm, setConfirm] = useState<'archive' | 'delete' | null>(null)
  const archive = useArchiveRoom(roomId)
  const restore = useRestoreRoom(roomId)
  const remove = useDeleteRoom(roomId)
  const canArchive = permissions.includes('can_archive')
  const canDelete = permissions.includes('can_delete')
  const busy = archive.isPending || restore.isPending || remove.isPending

  function reportError(error: unknown) {
    toast.error(errorMessage(error, t('actionFailed')))
  }

  async function deleteRoom() {
    try {
      await remove.mutateAsync()
      toast.success(t('deleted'))
      router.replace('/projects')
    } catch (error) {
      reportError(error)
    } finally {
      setConfirm(null)
    }
  }

  return (
    <>
      {canArchive &&
        (archived ? (
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() =>
              restore.mutate(undefined, {
                onSuccess: () => toast.success(t('restored')),
                onError: reportError,
              })
            }
          >
            <ArchiveRestoreIcon aria-hidden="true" />
            {t('restore')}
          </Button>
        ) : (
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() => setConfirm('archive')}
          >
            <ArchiveIcon aria-hidden="true" />
            {t('archive')}
          </Button>
        ))}
      {canDelete && (
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={busy}
          onClick={() => setConfirm('delete')}
        >
          <Trash2Icon aria-hidden="true" />
          {t('delete')}
        </Button>
      )}
      {confirm === 'archive' && canArchive && !archived && (
        <DeleteConfirmDialog
          open
          onOpenChange={(open) => !open && setConfirm(null)}
          title={t('archiveTitle')}
          description={t('archiveDescription')}
          confirmLabel={t('confirmArchive')}
          isPending={busy}
          onConfirm={() =>
            archive.mutate(undefined, {
              onSuccess: () => toast.success(t('archived')),
              onError: reportError,
              onSettled: () => setConfirm(null),
            })
          }
        />
      )}
      {confirm === 'delete' && canDelete && (
        <DeleteConfirmDialog
          open
          onOpenChange={(open) => !open && setConfirm(null)}
          title={t('deleteTitle')}
          description={t('deleteDescription')}
          isPending={busy}
          onConfirm={deleteRoom}
        />
      )}
    </>
  )
}
