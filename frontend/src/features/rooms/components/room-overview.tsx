'use client'

import { useTranslations } from 'next-intl'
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
import { useUpdateRoom } from '@/lib/hooks/use-rooms'
import type { RoomDetail, RoomResponseMode } from '@/lib/types/room'

const modes = ['mention_only', 'suggest'] as const

export function RoomOverview({ room }: { room: RoomDetail }) {
  const t = useTranslations('roomDetail')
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
      <SettingsSectionCard title={t('purpose')}>
        <p className="whitespace-pre-wrap break-words text-sm">
          {room.purpose || t('emptyPurpose')}
        </p>
      </SettingsSectionCard>
      <SettingsSectionCard title={t('instructions')}>
        <p className="text-sm text-muted-foreground">{t('emptyInstructions')}</p>
      </SettingsSectionCard>
      <SettingsSectionCard title={t('responseMode')} description={t('modeDescription')}>
        {canEdit ? (
          <Select<RoomResponseMode>
            value={room.response_mode}
            onValueChange={changeMode}
            disabled={update.isPending}
            items={modes.map((value) => ({ value, label: t(`modes.${value}`) }))}
          >
            <SelectTrigger aria-label={t('responseMode')}>
              <SelectValue />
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
