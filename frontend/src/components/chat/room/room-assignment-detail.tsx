'use client'

import { useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { DialogShell } from '@/components/shared/dialog-shell'
import { Button } from '@/components/ui/button'
import { RoomCandidateFiles } from '@/features/rooms/components/room-files-candidates'
import type { RoomTimelineState } from '@/lib/ag-ui/room-store'
import type { RoomTimelineAssignment, RoomTimelineItem } from '@/lib/ag-ui/room-types'
import { useRoomParticipantLabel } from './room-author-label'

interface Props {
  roomId: string
  assignment: RoomTimelineAssignment
  state: RoomTimelineState
  onClose: () => void
  onPublish: (item: RoomTimelineItem, clientRequestId: string) => Promise<void>
  onOpenFile: (versionId: string) => void
}

function DetailResult({
  item,
  canPublish,
  onPublish,
}: Pick<Props, 'onPublish'> & { item: RoomTimelineItem; canPublish: boolean }) {
  const t = useTranslations('roomTimeline.detail')
  const [confirmation, setConfirmation] = useState(false)
  const [outcome, setOutcome] = useState<'idle' | 'pending' | 'accepted' | 'error'>('idle')
  const requestId = useRef<string | null>(null)
  const submitted = useRef(false)
  const preview = item.status === 'preview'

  async function publish() {
    if (!canPublish || !confirmation || submitted.current) return
    submitted.current = true
    requestId.current ??= crypto.randomUUID()
    setOutcome('pending')
    try {
      await onPublish(item, requestId.current)
      setOutcome('accepted')
    } catch {
      submitted.current = false
      setOutcome('error')
    }
  }

  return (
    <section
      className="space-y-2"
      data-room-result-id={item.id}
      data-room-result-version={item.version}
    >
      <h3 className="text-sm font-medium">{t(preview ? 'preview' : 'published')}</h3>
      <p className="whitespace-pre-wrap text-sm wrap-anywhere">{item.body}</p>
      {canPublish &&
        (outcome === 'accepted' ? (
          <p role="status" className="text-sm text-muted-foreground">
            {t('accepted')}
          </p>
        ) : confirmation ? (
          <div className="moldy-muted-panel space-y-2 p-3">
            <p className="text-sm">{t('confirmPrompt')}</p>
            <div className="flex flex-wrap gap-2">
              <Button type="button" size="sm" onClick={publish} disabled={outcome === 'pending'}>
                {t('confirm')}
              </Button>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={outcome === 'pending'}
                onClick={() => setConfirmation(false)}
              >
                {t('back')}
              </Button>
            </div>
            {outcome === 'error' && (
              <p role="alert" className="text-sm text-destructive">
                {t('error')}
              </p>
            )}
          </div>
        ) : (
          <Button type="button" variant="outline" size="sm" onClick={() => setConfirmation(true)}>
            {t('publish')}
          </Button>
        ))}
    </section>
  )
}

const closedWaits = new Set([
  'answered',
  'edited',
  'resumed',
  'approved',
  'rejected',
  'resolved',
  'expired',
  'canceled',
  'completed',
])

export function RoomAssignmentDetail({
  roomId,
  assignment,
  state,
  onClose,
  onPublish,
  onOpenFile,
}: Props) {
  const t = useTranslations('roomTimeline.detail')
  const status = useTranslations('roomTimeline.assignments.status')
  const waitReason = useTranslations('roomTimeline.assignments.wait')
  const label = useRoomParticipantLabel()
  const current = state.assignments.find((row) => row.id === assignment.id)
  const ready =
    state.status === 'ready' && assignment.detailAllowed && current?.detailAllowed === true
  const denied =
    !assignment.detailAllowed ||
    state.status === 'denied' ||
    state.status === 'error' ||
    (state.status === 'ready' && !current?.detailAllowed)
  const items = ready ? state.items.filter((item) => item.assignmentId === assignment.id) : []
  const results = items.filter(
    (item) =>
      item.kind === 'result' &&
      item.body &&
      (item.status === 'preview' || item.status === 'published'),
  )
  const files = items.flatMap(({ kind, status, fileVersionId, name }) =>
    kind === 'file' && status === 'published' && fileVersionId && name
      ? [{ fileVersionId, name }]
      : [],
  )
  const waits = items.filter(
    (item) => item.kind === 'wait' && (item.status === 'pending' || closedWaits.has(item.status)),
  )
  const resultMessageIds = new Set(results.map((item) => item.messageId))
  const messages = ready
    ? state.messages.filter(
        (message) =>
          message.assignmentId === assignment.id &&
          !resultMessageIds.has(message.id) &&
          (message.state === 'posted' || message.state === 'edited') &&
          message.body,
      )
    : []
  const canPublish = ready && current.canPublish && assignment.canPublish

  return (
    <DialogShell
      open
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      size="lg"
    >
      <DialogShell.Header
        title={t('title')}
        description={
          ready
            ? t('summary', {
                name: label(current.assignee, state.participants),
                attempt: current.attemptNo,
                status: status(current.status),
              })
            : undefined
        }
      />
      <DialogShell.Body>
        {ready ? (
          <div key={state.resetGeneration} className="space-y-5">
            {messages.map((message) => (
              <section key={message.id} className="space-y-1" data-moldy-message-id={message.id}>
                <h3 className="text-sm font-medium">{t('message')}</h3>
                <p className="whitespace-pre-wrap text-sm wrap-anywhere">{message.body}</p>
              </section>
            ))}
            {waits.map((item) => (
              <p key={item.id} className="text-sm text-muted-foreground">
                {item.status === 'pending' && item.waitReason
                  ? waitReason(item.waitReason)
                  : t(item.status === 'pending' ? 'waitPending' : 'waitClosed')}
              </p>
            ))}
            {results.map((item) => (
              <DetailResult
                key={`${item.id}:${item.version}:${item.canPublish === true}`}
                item={item}
                canPublish={canPublish && item.canPublish === true && item.status === 'preview'}
                onPublish={onPublish}
              />
            ))}
            {files.map(({ fileVersionId, name }) => (
              <Button
                key={fileVersionId}
                type="button"
                variant="link"
                onClick={() => onOpenFile(fileVersionId)}
              >
                {t('openFile', { name })}
              </Button>
            ))}
            {!messages.length && !results.length && !files.length && !waits.length && (
              <p className="text-sm text-muted-foreground">{t('empty')}</p>
            )}
            {canPublish && (
              <RoomCandidateFiles
                roomId={roomId}
                assignmentId={assignment.id}
                canPublish
                resetGeneration={state.resetGeneration}
              />
            )}
          </div>
        ) : (
          <p role="status" className="text-sm text-muted-foreground">
            {t(denied ? 'denied' : 'loading')}
          </p>
        )}
      </DialogShell.Body>
    </DialogShell>
  )
}
