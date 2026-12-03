'use client'

import { useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { openRoomWorkTarget } from '@/features/rooms/room-panel-navigation'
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
  const previous = choices.existing_thread
  const recommended = candidates.find((p) => p.id === choices.recommended_id)
  const [inviting, setInviting] = useState(false)
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const sending = useRef(false)
  const keys = useRef(new Map<string, string>())

  async function decide(command: RoomCommand, choice: string) {
    if (sending.current) return
    sending.current = true
    setBusy(true)
    setFailed(false)
    const key = keys.current.get(choice) ?? crypto.randomUUID()
    keys.current.set(choice, key)
    try {
      await submit(command, key)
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
      <p className="text-sm">
        {recommended
          ? t('recommend', { name: label(recommended, participants) })
          : t(choices.no_action_suggested ? 'noAction' : candidates.length ? 'choose' : 'empty')}
      </p>
      <div className="flex flex-wrap gap-2">
        {previous && (
          <Button
            size="sm"
            variant="outline"
            onClick={() =>
              openRoomWorkTarget(roomId, previous.thread_id, previous.message_id, null)
            }
          >
            {t('openExisting')}
          </Button>
        )}
        {candidates.map((p) => (
          <Button
            key={p.id}
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() =>
              void decide(
                { operation: 'room_assign', taskId, expectedAssignmentId: null, agentId: p.id },
                p.id,
              )
            }
          >
            {t('assign', { name: label(p, participants) })}
          </Button>
        ))}
        {(['dismiss', 'cancel'] as const).map((choice) => (
          <Button
            key={choice}
            size="sm"
            variant="ghost"
            disabled={busy}
            onClick={() =>
              void decide({ operation: 'room_close_request', taskId, decision: choice }, choice)
            }
          >
            {t(choice)}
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
