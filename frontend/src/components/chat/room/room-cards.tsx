import { useRef, useState } from 'react'
import { ChevronRightIcon, FileTextIcon, RotateCcwIcon, SquareIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import type {
  RoomRosterEntry,
  RoomTimelineAssignment,
  RoomTimelineItem,
} from '@/lib/ag-ui/room-types'
import { useRoomParticipantLabel } from './room-author-label'

export interface RoomRequestCardsProps {
  requestId: string
  messageId: string
  messageVersion: number
  assignments: readonly RoomTimelineAssignment[]
  items?: readonly RoomTimelineItem[]
  participants?: readonly RoomRosterEntry[]
  onOpenAssignment?: (assignmentId: string) => void
  onCancelAssignment?: AssignmentAction
  onRequestAgain?: AssignmentAction
  onOpenFile?: (fileVersionId: string) => void
  onOpenResultMessage?: (messageId: string) => void
}

type AssignmentAction = (
  assignment: RoomTimelineAssignment,
  clientRequestId: string,
) => Promise<void>

function AssignmentActionButton({
  action,
  assignment,
  name,
  onAction,
}: {
  action: 'cancel' | 'retry'
  assignment: RoomTimelineAssignment
  name: string
  onAction: AssignmentAction
}) {
  const t = useTranslations('roomTimeline.assignments')
  const [state, setState] = useState<'ready' | 'pending' | 'accepted' | 'error'>('ready')
  const submitted = useRef(false)
  const commandId = useRef<string | null>(null)

  async function send() {
    if (submitted.current) return
    submitted.current = true
    commandId.current ??= crypto.randomUUID()
    setState('pending')
    try {
      await onAction(assignment, commandId.current)
      setState('accepted')
    } catch {
      submitted.current = false
      setState('error')
    }
  }

  const cancel = action === 'cancel'
  return (
    <div>
      <Button
        type="button"
        variant="ghost"
        size="sm"
        data-room-action={cancel ? 'cancel-assignment' : 'retry-assignment'}
        aria-label={t(cancel ? 'stopLabel' : 'requestAgainLabel', {
          name,
          number: assignment.attemptNo,
        })}
        disabled={state === 'pending' || state === 'accepted'}
        onClick={send}
      >
        {cancel ? <SquareIcon aria-hidden="true" /> : <RotateCcwIcon aria-hidden="true" />}
        {t(cancel ? 'stop' : 'requestAgain')}
      </Button>
      {state === 'error' && (
        <p role="alert" className="text-xs text-muted-foreground">
          {t('actionError')}
        </p>
      )}
    </div>
  )
}

const statusColors = {
  queued: 'moldy-status-info',
  running: 'moldy-status-info',
  waiting: 'moldy-status-warn',
  completed: 'moldy-status-success',
  failed: 'moldy-status-danger',
  canceled: '',
  rejected: 'moldy-status-danger',
} as const

const localizedReasons = new Set([
  'turn',
  'approval',
  'question',
  'connection',
  'budget',
  'stop',
  'held',
  'result_unknown',
  'observe_interrupt',
])

function PublishedItem({
  item,
  onOpenFile,
  onOpenResultMessage,
}: {
  item: RoomTimelineItem
  onOpenFile?: RoomRequestCardsProps['onOpenFile']
  onOpenResultMessage?: RoomRequestCardsProps['onOpenResultMessage']
}) {
  const t = useTranslations('roomTimeline.assignments')
  if (item.kind === 'file' && item.status === 'published' && item.fileVersionId) {
    const versionId = item.fileVersionId
    const filename = item.name || t('file')
    return onOpenFile ? (
      <Button
        type="button"
        variant="link"
        size="sm"
        className="h-auto max-w-full justify-start px-0"
        aria-label={t('openFile', { name: filename })}
        onClick={() => onOpenFile(versionId)}
      >
        <FileTextIcon aria-hidden="true" />
        <span className="min-w-0 truncate">{filename}</span>
      </Button>
    ) : (
      <span className="flex min-w-0 items-center gap-1 text-sm">
        <FileTextIcon aria-hidden="true" className="size-4 shrink-0" />
        <span className="break-all">{filename}</span>
      </span>
    )
  }
  if (item.kind === 'result' && item.status === 'published' && item.messageId) {
    const target = item.messageId
    return onOpenResultMessage ? (
      <Button
        type="button"
        variant="link"
        size="sm"
        className="h-auto w-fit px-0"
        data-room-action="open-result"
        onClick={() => onOpenResultMessage(target)}
      >
        {t('openResult')}
        <ChevronRightIcon aria-hidden="true" />
      </Button>
    ) : (
      <span className="text-xs text-muted-foreground">{t('result')}</span>
    )
  }
  if (item.kind === 'result' && item.body && item.status === 'published') {
    return (
      <div className="grid gap-0.5 text-sm">
        <span className="text-xs text-muted-foreground">{t('result')}</span>
        <p className="whitespace-pre-wrap wrap-anywhere">{item.body}</p>
      </div>
    )
  }
  return null
}

export function RoomRequestCards({
  requestId,
  messageId,
  messageVersion,
  assignments,
  items = [],
  participants,
  onOpenAssignment,
  onCancelAssignment,
  onRequestAgain,
  onOpenFile,
  onOpenResultMessage,
}: RoomRequestCardsProps) {
  const t = useTranslations('roomTimeline.assignments')
  const label = useRoomParticipantLabel()
  const matched = assignments.filter(
    (assignment) => assignment.requestId === requestId && assignment.messageId === messageId,
  )
  if (matched.length === 0) return null
  return (
    <ul
      aria-label={t('label')}
      className="moldy-muted-panel min-w-0 divide-y divide-border"
      data-room-request-id={requestId}
    >
      {matched.map((assignment) => {
        const name = label(assignment.assignee, participants)
        const number = assignment.attemptNo
        const status =
          assignment.status === 'running' && assignment.waitReason ? 'waiting' : assignment.status
        const color = statusColors[status]
        const reason = assignment.waitReason
        return (
          <li key={assignment.id} className="min-w-0">
            <article
              className="grid min-w-0 gap-2 p-3"
              data-room-assignment-id={assignment.id}
              data-room-assignment-status={assignment.status}
            >
              <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1">
                <span className="min-w-0 text-sm font-medium wrap-anywhere">{name}</span>
                <span className="text-xs tabular-nums text-muted-foreground">
                  {t('attempt', { number })}
                </span>
                <Badge variant="secondary" className={color && `moldy-status-soft ${color}`}>
                  {t(`status.${status}`)}
                </Badge>
              </div>
              {reason && localizedReasons.has(reason) && (
                <p className="text-sm text-muted-foreground">{t(`wait.${reason}`)}</p>
              )}
              {items
                .filter((item) => item.assignmentId === assignment.id)
                .map((item) => (
                  <PublishedItem
                    key={item.id}
                    item={item}
                    onOpenFile={onOpenFile}
                    onOpenResultMessage={onOpenResultMessage}
                  />
                ))}
              {!assignment.detailAllowed && (
                <p className="text-xs text-muted-foreground">{t('restricted')}</p>
              )}
              {((assignment.detailAllowed && onOpenAssignment) ||
                (assignment.canCancel && onCancelAssignment) ||
                (assignment.canRetry && onRequestAgain)) && (
                <div className="flex flex-wrap gap-x-3 gap-y-1">
                  {assignment.detailAllowed && onOpenAssignment && (
                    <Button
                      type="button"
                      variant="link"
                      size="sm"
                      className="px-0"
                      data-room-action="open-assignment"
                      aria-label={t('details', { name, number })}
                      onClick={() => onOpenAssignment(assignment.id)}
                    >
                      {t('open')}
                      <ChevronRightIcon aria-hidden="true" />
                    </Button>
                  )}
                  {assignment.canCancel && onCancelAssignment && (
                    <AssignmentActionButton
                      key={`cancel:${assignment.id}`}
                      action="cancel"
                      assignment={assignment}
                      name={name}
                      onAction={onCancelAssignment}
                    />
                  )}
                  {assignment.canRetry && onRequestAgain && (
                    <AssignmentActionButton
                      key={`retry:${assignment.id}:${messageVersion}`}
                      action="retry"
                      assignment={assignment}
                      name={name}
                      onAction={onRequestAgain}
                    />
                  )}
                </div>
              )}
            </article>
          </li>
        )
      })}
    </ul>
  )
}
