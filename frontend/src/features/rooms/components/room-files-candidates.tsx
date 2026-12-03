'use client'

import { useTranslations } from 'next-intl'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { useInvalidateRoomFiles, useRoomFileCandidates } from '@/lib/hooks/use-room-files'
import { RoomFilesList } from './room-files-list'

export function RoomCandidateFiles({
  roomId,
  assignmentId,
  canPublish = false,
  resetGeneration = 0,
}: {
  roomId: string
  assignmentId: string
  canPublish?: boolean
  resetGeneration?: number
}) {
  const t = useTranslations('roomFiles')
  const list = useRoomFileCandidates(roomId, assignmentId, canPublish, resetGeneration)
  const onChanged = useInvalidateRoomFiles(roomId)
  if (!canPublish) return null
  return (
    <SettingsSectionCard title={t('candidates')}>
      {list.data ? (
        <RoomFilesList
          key={`${roomId}/${assignmentId}/${resetGeneration}`}
          roomId={roomId}
          versions={list.data.items}
          candidate
          assignmentId={assignmentId}
          onChanged={onChanged}
        />
      ) : (
        <p role="status" className="text-sm text-muted-foreground">
          {t(list.isError ? 'unavailable' : 'loading')}
        </p>
      )}
    </SettingsSectionCard>
  )
}
