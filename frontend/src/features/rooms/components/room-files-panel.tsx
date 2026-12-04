'use client'

import { useTranslations } from 'next-intl'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { useInvalidateRoomFiles, useRoomFileVersions } from '@/lib/hooks/use-room-files'
import { RoomFilesList } from './room-files-list'
import { RoomFilesUpload } from './room-files-upload'

export function RoomFilesPanel({
  roomId,
  canEdit,
  onOpenAssignment,
  canOpenAssignment,
  resetGeneration = 0,
}: {
  roomId: string
  canEdit: boolean
  onOpenAssignment?: (id: string) => void
  canOpenAssignment?: (id: string) => boolean
  resetGeneration?: number
}) {
  const t = useTranslations('roomFiles')
  const list = useRoomFileVersions(roomId, true, resetGeneration)
  const onChanged = useInvalidateRoomFiles(roomId)
  return (
    <SettingsSectionCard title={t('shared')}>
      {list.data ? (
        <div key={`${roomId}/${resetGeneration}`} className="space-y-5">
          <RoomFilesList
            roomId={roomId}
            versions={list.data.items}
            canEdit={canEdit}
            onOpenAssignment={onOpenAssignment}
            canOpenAssignment={canOpenAssignment}
            onChanged={onChanged}
          />
          {canEdit && (
            <RoomFilesUpload roomId={roomId} versions={list.data.items} onChanged={onChanged} />
          )}
        </div>
      ) : (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <p role="status">{t(list.isError ? 'unavailable' : 'loading')}</p>
          {list.isError && (
            <Button type="button" variant="outline" size="sm" onClick={() => void list.refetch()}>
              {t('retry')}
            </Button>
          )}
        </div>
      )}
    </SettingsSectionCard>
  )
}
