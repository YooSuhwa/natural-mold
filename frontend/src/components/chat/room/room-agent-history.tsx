'use client'

import { useState } from 'react'
import { useFormatter, useTranslations } from 'next-intl'
import { DialogShell } from '@/components/shared/dialog-shell'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { Button } from '@/components/ui/button'
import { openRoomWorkTarget } from '@/features/rooms/room-panel-navigation'
import type { RoomRosterEntry } from '@/lib/ag-ui/room-types'
import { useRoomAgentHistory } from '@/lib/hooks/use-rooms'
import { useRoomParticipantLabel } from './room-author-label'

const pageSize = 12
export function RoomAgentHistory({
  roomId,
  agentId,
  participants,
  close,
  onFile,
}: {
  roomId: string
  agentId: string
  participants: readonly RoomRosterEntry[]
  close: () => void
  onFile: (id: string) => void
}) {
  const t = useTranslations('roomWork')
  const status = useTranslations('roomTimeline.assignments.status')
  const format = useFormatter()
  const label = useRoomParticipantLabel()
  const agent = participants.find((p) => p.kind === 'agent' && p.id === agentId)
  const [current, setCurrent] = useState(true)
  const [offset, setOffset] = useState(0)
  const query = useRoomAgentHistory(roomId, agentId, current, offset, pageSize)
  return (
    <DialogShell
      open
      onOpenChange={(open) => {
        if (!open) close()
      }}
    >
      <DialogShell.Header
        title={agent ? t('agentHistory', { name: label(agent, participants) }) : t('history')}
      />
      <DialogShell.Body className="space-y-3">
        <div className="flex flex-wrap gap-2">
          {([true, false] as const).map((active) => (
            <Button
              key={String(active)}
              variant={current === active ? 'secondary' : 'ghost'}
              aria-pressed={current === active}
              size="sm"
              onClick={() => {
                setOffset(0)
                setCurrent(active)
              }}
            >
              {t(active ? 'current' : 'previousAttempts')}
            </Button>
          ))}
        </div>
        {query.isError ? (
          <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
        ) : !query.data ? (
          <p role="status">{t('loading')}</p>
        ) : (
          <ul className="space-y-2">
            {query.data.items.map((row) => (
              <li
                key={row.assignment.id}
                className="space-y-2 border-t py-3"
                data-room-history-assignment={row.assignment.id}
              >
                <p className="text-sm font-medium wrap-anywhere">{row.message_label}</p>
                <p className="text-sm text-muted-foreground">
                  {t('attemptStatus', {
                    attempt: row.assignment.attemptNo,
                    status: status(row.assignment.status),
                    time: format.dateTime(new Date(row.updated_at), {
                      dateStyle: 'short',
                      timeStyle: 'short',
                    }),
                  })}
                </p>
                <div className="flex flex-wrap gap-2">
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() =>
                      openRoomWorkTarget(roomId, row.thread_id, row.assignment.messageId, null)
                    }
                  >
                    {t('thread')}
                  </Button>
                  {row.assignment.detailAllowed && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() =>
                        openRoomWorkTarget(
                          roomId,
                          row.thread_id,
                          row.assignment.messageId,
                          row.assignment.id,
                        )
                      }
                    >
                      {t('detail')}
                    </Button>
                  )}
                  {row.result_ids.map((id, index) => (
                    <Button
                      key={id}
                      variant="link"
                      size="sm"
                      onClick={() => openRoomWorkTarget(roomId, row.thread_id, id, null)}
                    >
                      {t('result', { number: index + 1 })}
                    </Button>
                  ))}
                  {row.files.map((file) => (
                    <Button key={file.id} size="sm" variant="link" onClick={() => onFile(file.id)}>
                      {t('fileVersion', { name: file.name, version: file.version })}
                    </Button>
                  ))}
                </div>
              </li>
            ))}
          </ul>
        )}
        {query.data?.items.length === 0 && (
          <p role="status" className="text-sm text-muted-foreground">
            {t('empty')}
          </p>
        )}
        {offset > 0 && (
          <Button size="sm" variant="ghost" onClick={() => setOffset(offset - pageSize)}>
            {t('previous')}
          </Button>
        )}
        {query.data?.has_more && (
          <Button size="sm" variant="ghost" onClick={() => setOffset(offset + pageSize)}>
            {t('next')}
          </Button>
        )}
      </DialogShell.Body>
    </DialogShell>
  )
}
