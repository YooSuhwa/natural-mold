'use client'

import { useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { InviteRoomAgent } from '@/features/rooms/components/room-agents-panel'
import type { RoomCommand, RoomRosterEntry } from '@/lib/ag-ui/room-types'
import type { RoomWorkItem } from '@/lib/types/room-work'
import { useRoomParticipantLabel } from './room-author-label'

export function RoomRoutingChoice({
  roomId,
  taskId,
  choices,
  participants,
  submit,
  refresh,
}: {
  roomId: string
  taskId: string
  choices: NonNullable<RoomWorkItem['routing_choices']>
  participants: readonly RoomRosterEntry[]
  submit: (command: RoomCommand, key: string) => Promise<void>
  refresh: () => Promise<unknown>
}) {
  const t = useTranslations('roomWork.routing')
  const label = useRoomParticipantLabel()
  const candidates = participants.filter(
    (p) => p.kind === 'agent' && p.canRequest && choices.candidate_ids.includes(p.id),
  )
  const [inviting, setInviting] = useState(false)
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const sending = useRef(false)
  const keys = useRef(new Map<string, string>())

  async function assign(agentId: string) {
    if (sending.current) return
    sending.current = true
    setBusy(true)
    setFailed(false)
    const key = keys.current.get(agentId) ?? crypto.randomUUID()
    keys.current.set(agentId, key)
    try {
      await submit({ operation: 'room_assign', taskId, expectedAssignmentId: null, agentId }, key)
    } catch {
      setFailed(true)
    } finally {
      try {
        await refresh()
      } finally {
        sending.current = false
        setBusy(false)
      }
    }
  }

  return (
    <div className="moldy-muted-panel space-y-2 p-3">
      <p className="text-sm">{t(candidates.length ? 'choose' : 'empty')}</p>
      <div className="flex flex-wrap gap-2">
        {candidates.map((p) => (
          <Button
            key={p.id}
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() => void assign(p.id)}
          >
            {t('assign', { name: label(p, participants) })}
          </Button>
        ))}
        {choices.can_invite && (
          <Button size="sm" variant="ghost" onClick={() => setInviting(true)}>
            {t('invite')}
          </Button>
        )}
      </div>
      {failed && <p role="alert">{t('failed')}</p>}
      {inviting && (
        <InviteRoomAgent
          roomId={roomId}
          onClose={() => {
            setInviting(false)
            void refresh()
          }}
        />
      )}
    </div>
  )
}
