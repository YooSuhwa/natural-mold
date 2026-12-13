'use client'

import { useFormatter, useTranslations } from 'next-intl'
import type { RoomSummary } from '@/lib/types/room'

export function RoomActivityIndicator({ room }: { room: RoomSummary }) {
  const t = useTranslations('roomsList')
  const format = useFormatter()
  const activity = room.activity
  if (!activity) return null
  const count = activity.badge_count
  return (
    <span className="ml-auto inline-flex shrink-0 items-center gap-1 text-xs text-muted-foreground">
      {count > 0 && (
        <span
          aria-label={t('personalActivity', { count })}
          className="rounded-full bg-status-danger-bg px-1.5 font-medium text-status-danger-text"
        >
          {count > 99 ? '99+' : count}
        </span>
      )}
      {activity.decisions > 0 ? (
        <span aria-label={t('decisionsCount', { count: activity.decisions })}>
          {t('needsResponse')}
        </span>
      ) : activity.running ? (
        <span>{t('myRunning')}</span>
      ) : (
        <time dateTime={room.last_activity_at}>
          {format.relativeTime(new Date(room.last_activity_at), new Date())}
        </time>
      )}
    </span>
  )
}
