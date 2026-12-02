'use client'

import { useTranslations } from 'next-intl'

import {
  useRoomGrantProjection,
  useRoomGrantProjectionWatches,
} from '@/lib/hooks/use-room-grant-projection'
import type { RoomGrantProjectionWatch } from '@/lib/types/grant'
import type { ShareEntry } from './share-backend'

function ProjectionNotice({
  roomId,
  watch,
  entry,
}: {
  roomId: string
  watch: RoomGrantProjectionWatch
  entry?: ShareEntry
}) {
  const t = useTranslations('sharing.projection')
  const status = useRoomGrantProjection(roomId, watch)

  if (status === 'confirmed' && !entry) return null
  const name =
    status === 'pending' || status === 'confirmed' || status === 'stopped'
      ? entry?.principal.displayName
      : null
  return (
    <p role="status" className="moldy-muted-panel px-3 py-2 text-sm">
      {name ? <span className="mr-2 font-medium">{name}</span> : null}
      <span>{t(status === 'forbidden' ? 'denied' : status)}</span>
    </p>
  )
}

export function RoomGrantProjectionStatus({
  roomId,
  entries,
}: {
  roomId: string
  entries: ShareEntry[]
}) {
  const watches = useRoomGrantProjectionWatches(roomId)
  return (
    watches.data?.map((watch) => (
      <ProjectionNotice
        key={`${watch.grantId}:${watch.grantedAt}`}
        roomId={roomId}
        watch={watch}
        entry={entries.find((entry) => entry.revokeId === watch.grantId)}
      />
    )) ?? null
  )
}
