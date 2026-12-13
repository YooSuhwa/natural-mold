'use client'

import { useTranslations } from 'next-intl'
import { useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'

import { useApiErrorMessage } from '@/components/shared/api-error-state'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { roomQueryKeys } from '@/lib/query-keys/rooms'
import { useRoomsAvailability, useUpdateRoom } from '@/lib/hooks/use-rooms'
import type { RoomDetail, RoomResponseMode } from '@/lib/types/room'

import { RoomMetadataField } from './room-metadata-field'

const fields = ['name', 'purpose', 'instructions'] as const
const modes = ['mention_only', 'suggest', 'automatic'] as const

export function RoomOverview({ room }: { room: RoomDetail }) {
  const t = useTranslations('roomDetail')
  const client = useQueryClient()
  const { orgId, userId } = useRoomsAvailability()
  const errorMessage = useApiErrorMessage()
  const update = useUpdateRoom(room.id)
  const canEdit = !room.archived_at && room.permissions.includes('can_edit_room')

  function changeMode(value: RoomResponseMode | null) {
    if (!value || !canEdit || value === room.response_mode) return
    update.mutate(
      { response_mode: value },
      {
        onSuccess: () => toast.success(t('modeUpdated')),
        onError: (error) => toast.error(errorMessage(error, t('actionFailed'))),
      },
    )
  }

  return (
    <div className="grid gap-4 lg:grid-cols-2">
      {fields.map((field) => (
        <RoomMetadataField
          key={field}
          room={room}
          field={field}
          onRefresh={async () => {
            await Promise.all([
              client.invalidateQueries({
                queryKey: roomQueryKeys.query(orgId, userId, 'detail', room.id),
              }),
              client.invalidateQueries({ queryKey: roomQueryKeys.query(orgId, userId, 'list') }),
            ])
          }}
        />
      ))}
      <SettingsSectionCard title={t('responseMode')} description={t('modeDescription')}>
        {canEdit ? (
          <Select<RoomResponseMode>
            value={room.response_mode}
            onValueChange={changeMode}
            disabled={update.isPending}
            items={modes.map((value) => ({ value, label: t(`modes.${value}`) }))}
          >
            <SelectTrigger aria-label={t('responseMode')}>
              <SelectValue>{t(`modes.${room.response_mode}`)}</SelectValue>
            </SelectTrigger>
            <SelectContent>
              {modes.map((value) => (
                <SelectItem key={value} value={value}>
                  {t(`modes.${value}`)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        ) : (
          <p className="text-sm">{t(`modes.${room.response_mode}`)}</p>
        )}
      </SettingsSectionCard>
    </div>
  )
}
