import { useState } from 'react'
import Image from 'next/image'
import { BotIcon, CircleUserRoundIcon, CogIcon } from 'lucide-react'
import { API_BASE } from '@/lib/api/client'
import type { RoomTimelineAuthor } from '@/lib/ag-ui/room-types'

interface AvatarProps {
  roomId: string
  participantId?: string
  kind: RoomTimelineAuthor['kind']
  avatarRef?: string | null
  label: string
}

export function RoomParticipantAvatar({
  roomId,
  participantId,
  kind,
  avatarRef,
  label,
}: AvatarProps) {
  const [failed, setFailed] = useState<string | null>(null)
  const path = `/api/rooms/${encodeURIComponent(roomId)}/authors/${kind}/${encodeURIComponent(participantId ?? '')}/avatar`
  const validRef = participantId && (kind === 'agent' || kind === 'user') && avatarRef === path
  if (validRef && avatarRef && failed !== avatarRef) {
    return (
      <Image
        src={`${API_BASE}${avatarRef}`}
        alt={label}
        width={28}
        height={28}
        unoptimized
        onError={() => setFailed(avatarRef)}
        className="size-7 shrink-0 rounded-full object-cover"
      />
    )
  }
  const Icon = kind === 'agent' ? BotIcon : kind === 'system' ? CogIcon : CircleUserRoundIcon
  return (
    <span
      role="img"
      aria-label={label}
      className="flex size-7 shrink-0 items-center justify-center rounded-full bg-muted text-muted-foreground"
    >
      <Icon className="size-4" aria-hidden="true" />
    </span>
  )
}
