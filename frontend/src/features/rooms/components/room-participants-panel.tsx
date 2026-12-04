'use client'

import { useTranslations } from 'next-intl'

import { ApiErrorState } from '@/components/shared/api-error-state'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { useRoomParticipants } from '@/lib/hooks/use-rooms'
import type { RoomDetail } from '@/lib/types/room'

import { RoomAgentsPanel } from './room-agents-panel'
import { RoomShareManagement } from './room-share-management'

export function RoomParticipantsPanel({
  room,
  onHistory,
}: {
  room: RoomDetail
  onHistory: (agentId: string) => void
}) {
  const t = useTranslations('roomDetail')
  const list = useTranslations('roomsList')
  const query = useRoomParticipants(room.id)
  if (query.isError) return <ApiErrorState error={query.error} onRetry={() => query.refetch()} />
  if (!query.data) return <p role="status">{t('loading')}</p>
  const { humans, agents } = query.data
  const canInvite = !room.archived_at && room.permissions.includes('can_share')

  return (
    <div className="space-y-4">
      <SettingsSectionCard
        title={t('people', { count: humans.length })}
        actions={
          room.permissions.includes('can_revoke') ? (
            <RoomShareManagement
              key={String(canInvite)}
              roomId={room.id}
              name={room.name || list('untitled')}
              canInvite={canInvite}
            />
          ) : undefined
        }
      >
        <ul className="divide-y divide-border">
          {humans.map((person) => (
            <li
              key={person.user_id}
              className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 py-2 text-sm"
            >
              <span className="min-w-0 break-words font-medium">
                {person.display_name || t('unknownMember')}
              </span>
              <span className="flex flex-wrap items-center gap-2">
                <span>{t(`roles.${person.role}`)}</span>
                {person.sources
                  .filter((source) => source !== 'owner')
                  .map((source) => (
                    <span key={source} className="text-xs text-muted-foreground">
                      {t(`sources.${source}`)}
                    </span>
                  ))}
              </span>
            </li>
          ))}
        </ul>
      </SettingsSectionCard>
      <RoomAgentsPanel
        onHistory={onHistory}
        roomId={room.id}
        agents={agents}
        canManage={!room.archived_at && room.permissions.includes('can_manage_agents')}
      />
    </div>
  )
}
