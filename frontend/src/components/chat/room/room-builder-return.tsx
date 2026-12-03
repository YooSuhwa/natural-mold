'use client'

import { useState, useRef } from 'react'
import { useSearchParams, useRouter } from 'next/navigation'
import { useTranslations } from 'next-intl'
import { useQuery } from '@tanstack/react-query'
import { builderApi } from '@/lib/api/builder'
import { roomsApi } from '@/lib/api/rooms'
import { Button } from '@/components/ui/button'
import { ResourceShareDialog } from '@/components/sharing/resource-share-dialog'
import { canonicalRoomId } from '@/features/rooms/room-id'
import type { RoomCommand, RoomRosterEntry } from '@/lib/ag-ui/room-types'

export function BuildRoomAgent({ roomId, taskId }: { roomId: string; taskId: string }) {
  const t = useTranslations('roomWork.builder')
  const router = useRouter()
  const key = useRef<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  async function start() {
    const origin = window.location.href
    setBusy(true)
    setFailed(false)
    try {
      key.current ??= crypto.randomUUID()
      const session = await builderApi.start(t('initial'), key.current, undefined, {
        room_id: roomId,
        task_id: taskId,
      })
      if (window.location.href === origin)
        router.push(`/agents/new/conversational?sessionId=${session.id}`)
    } catch {
      setFailed(true)
    } finally {
      setBusy(false)
    }
  }
  return (
    <>
      <Button disabled={busy} size="sm" variant="outline" onClick={() => void start()}>
        {t('start')}
      </Button>
      {failed && <p role="alert">{t('failed')}</p>}
    </>
  )
}

export function BuilderReturnChoice({
  roomId,
  participants,
  submit,
  refresh,
}: {
  roomId: string
  participants: readonly RoomRosterEntry[]
  submit: (command: RoomCommand, key: string) => Promise<void>
  refresh: () => Promise<unknown>
}) {
  const sessionId = canonicalRoomId(useSearchParams()?.get('builderSession') ?? '')
  const t = useTranslations('roomWork.builder')
  const query = useQuery({
    queryKey: ['room-builder-return', roomId, sessionId],
    queryFn: async ({ signal }) => {
      if (!sessionId) return null
      const { room_id, agent_id, open, own_request, confirmation_key } =
        await builderApi.roomReturn(sessionId, signal)
      return room_id === roomId && confirmation_key && agent_id
        ? { agent_id, open, own_request }
        : null
    },
    enabled: !!sessionId,
    retry: false,
    gcTime: 0,
  })
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const [done, setDone] = useState(false)
  const [sharing, setSharing] = useState(false)
  const saved = query.data
  if (!saved || !saved.open || done || !sessionId || query.isError) return null
  const invited = participants.find((p) => p.kind === 'agent' && p.id === saved.agent_id)
  async function act(action: 'invite' | 'confirm' | 'own', session: string) {
    setBusy(true)
    setFailed(false)
    try {
      const fresh = await builderApi.roomReturn(session)
      if (
        fresh.room_id !== roomId ||
        !fresh.open ||
        !fresh.agent_id ||
        !fresh.confirmation_key ||
        !fresh.new_work_key
      )
        throw new Error('Room request changed')
      if (action === 'invite')
        await roomsApi.inviteAgent(roomId, { agent_id: fresh.agent_id, role: 'member' })
      else if (action === 'confirm') {
        await submit(
          {
            operation: 'room_assign',
            taskId: fresh.task_id,
            agentId: fresh.agent_id,
            expectedAssignmentId: null,
          },
          fresh.confirmation_key,
        )
        setDone(true)
      } else {
        if (!fresh.message || fresh.own_request) throw new Error('Room source changed')
        await submit(
          {
            operation: 'room_post',
            builderReturnSessionId: session,
            text: fresh.message,
            recipientIds: [{ kind: 'agent', id: fresh.agent_id }],
            replyToMessageId: fresh.message_id,
          },
          fresh.new_work_key,
        )
        setDone(true)
      }
      await refresh()
      await query.refetch()
    } catch {
      setFailed(true)
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className="moldy-muted-panel space-y-2 p-3" aria-label={t('created')}>
      <p>{t('created')}</p>
      <div className="flex flex-wrap gap-2">
        {!invited ? (
          <Button size="sm" disabled={busy} onClick={() => void act('invite', sessionId)}>
            {t('invite')}
          </Button>
        ) : (
          <>
            <Button size="sm" disabled={busy} onClick={() => void act('confirm', sessionId)}>
              {t(saved.own_request ? 'assign' : 'propose')}
            </Button>
            {!saved.own_request && (
              <>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  onClick={() => setSharing(true)}
                >
                  {t('share')}
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={busy || !invited.canRequest}
                  onClick={() => void act('own', sessionId)}
                >
                  {t('own')}
                </Button>
              </>
            )}
          </>
        )}
      </div>
      {failed && <p role="alert">{t('failed')}</p>}
      {sharing && (
        <ResourceShareDialog
          open
          onOpenChange={setSharing}
          resourceType="agent"
          resourceId={saved.agent_id}
          resourceName={invited?.displayName ?? t('created')}
        />
      )}
    </section>
  )
}
