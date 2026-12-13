import { withProtectedFileVersion } from '@/lib/api/protected-url'
import { useState, type ReactNode } from 'react'
import Image from 'next/image'
import { BotIcon, CircleUserRoundIcon, CogIcon } from 'lucide-react'
import { API_BASE } from '@/lib/api/client'
import { isRoomAuthorAvatarRef } from '@/lib/ag-ui/room-avatar-ref'
import type { RoomTimelineAuthor } from '@/lib/ag-ui/room-types'
import { cn } from '@/lib/utils'

interface AvatarProps {
  roomId: string
  participantId?: string
  kind: RoomTimelineAuthor['kind']
  avatarRef?: string | null
  avatarInitials?: string | null
  avatarColor?: RoomTimelineAuthor['avatarColor']
  label: string
}

export function RoomParticipantAvatar({
  roomId,
  participantId,
  kind,
  avatarRef,
  avatarInitials,
  avatarColor,
  label,
}: AvatarProps) {
  const identified = Boolean(participantId) && (kind === 'user' || kind === 'agent')
  const Icon = kind === 'agent' ? BotIcon : kind === 'system' ? CogIcon : CircleUserRoundIcon
  const color = identified ? avatarColor : undefined
  const fallback = (
    <span
      role="img"
      aria-label={label}
      className={cn(
        'flex size-7 shrink-0 items-center justify-center rounded-full text-xs font-semibold',
        color ? `moldy-user-avatar moldy-user-avatar-${color}` : 'bg-muted text-muted-foreground',
      )}
    >
      {identified && avatarInitials ? (
        <span aria-hidden="true">{avatarInitials}</span>
      ) : (
        <Icon className="size-4" aria-hidden="true" />
      )}
    </span>
  )
  if (
    !participantId ||
    (kind !== 'user' && kind !== 'agent') ||
    !avatarRef ||
    !isRoomAuthorAvatarRef(roomId, kind, participantId, avatarRef)
  )
    return fallback
  return <RoomPhoto key={avatarRef} source={avatarRef} label={label} fallback={fallback} />
}

function RoomPhoto({
  source,
  label,
  fallback,
}: {
  source: string
  label: string
  fallback: ReactNode
}) {
  const [failed, setFailed] = useState(false)
  if (failed) return fallback
  return (
    <Image
      src={withProtectedFileVersion(`${API_BASE}${source}`)}
      alt={label}
      width={28}
      height={28}
      unoptimized
      onError={() => setFailed(true)}
      className="size-7 shrink-0 rounded-full object-cover"
    />
  )
}
