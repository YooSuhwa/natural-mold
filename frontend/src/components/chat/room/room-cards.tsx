import { Fragment, useRef, useState, type ReactNode } from 'react'
import { ChevronRightIcon, FileTextIcon, RotateCcwIcon, SquareIcon } from 'lucide-react'
import { useFormatter, useTranslations } from 'next-intl'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import type {
  RoomRosterEntry,
  RoomTimelineAssignment,
  RoomTimelineItem,
} from '@/lib/ag-ui/room-types'
import {
  RoomCardFollowup,
  type RoomFollowupAction,
  type RoomFollowupStatus,
} from './room-cards-followup'
import { useRoomParticipantLabel } from './room-author-label'
import { RoomResultHandoff, type HandoffAction } from './room-result-handoff'

export interface RoomRequestCardsProps {
  requestId: string
  messageId: string
  messageVersion: number
  assignments: readonly RoomTimelineAssignment[]
  items?: readonly RoomTimelineItem[]
  renderInlineWait?: (item: RoomTimelineItem) => ReactNode
  foldPeerExchanges?: boolean
  participants?: readonly RoomRosterEntry[]
  onOpenAssignment?: (assignmentId: string) => void
  onCancelAssignment?: AssignmentAction
  onRequestAgain?: AssignmentAction
  onHandoff?: HandoffAction
  onFollowup?: RoomFollowupAction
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

interface FollowupReceipt {
  assignmentId: string
  clientRequestId: string
  status: RoomFollowupStatus | null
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
  'peer_reply',
  'peer_approval',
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
  assignments,
  ...actions
}: RoomRequestCardsProps) {
  const t = useTranslations('roomTimeline.assignments')
  const tasks = new Map<string, RoomTimelineAssignment[]>()
  for (const assignment of assignments) {
    if (assignment.requestId !== requestId || assignment.messageId !== messageId) continue
    const attempts = tasks.get(assignment.taskId)
    if (attempts) attempts.push(assignment)
    else tasks.set(assignment.taskId, [assignment])
  }
  if (!tasks.size) return null
  return (
    <div data-room-request-id={requestId} className="moldy-muted-panel min-w-0">
      <ul aria-label={t('label')} className="divide-y divide-border">
        {Array.from(tasks, ([taskId, attempts]) => {
          const canReadReceipt = Boolean(
            actions.onFollowup && attempts.some((a) => a.detailAllowed || a.canFollowup),
          )
          return (
            <RoomTaskCards
              key={`${taskId}:${canReadReceipt}`}
              {...actions}
              assignments={attempts}
            />
          )
        })}
      </ul>
    </div>
  )
}

function RoomTaskCards({
  messageVersion,
  assignments,
  items = [],
  participants,
  foldPeerExchanges,
  onHandoff,
  onOpenAssignment,
  onCancelAssignment,
  onRequestAgain,
  onFollowup,
  renderInlineWait,
  onOpenFile,
  onOpenResultMessage,
}: Omit<RoomRequestCardsProps, 'requestId' | 'messageId'>) {
  const format = useFormatter()
  const clock = (stamp: string | undefined) =>
    stamp ? (
      <time className="text-xs tabular-nums text-muted-foreground" dateTime={stamp}>
        {format.dateTime(new Date(stamp), { hour: '2-digit', minute: '2-digit' })}
      </time>
    ) : null
  const routing = useTranslations('roomWork.routing')
  const t = useTranslations('roomTimeline.assignments')
  const label = useRoomParticipantLabel()
  const [receipt, setReceipt] = useState<FollowupReceipt | null>(null)
  // A successful follow-up can replace its source attempt before the receipt arrives.
  // Keep only the verified disposition with its request and task, never the instruction.
  const receive: RoomFollowupAction | undefined =
    onFollowup &&
    (async (source, text, id) => {
      setReceipt({ assignmentId: source.id, clientRequestId: id, status: null })
      const status = await onFollowup(source, text, id)
      setReceipt((current) => (current?.clientRequestId === id ? { ...current, status } : current))
      return status
    })
  return (
    <li className="min-w-0">
      {assignments.map((assignment) => {
        const name = label(assignment.assignee, participants)
        const number = assignment.attemptNo
        const status =
          assignment.status === 'running' && assignment.waitReason ? 'waiting' : assignment.status
        const newAttempt = ['completed', 'failed', 'canceled', 'rejected'].includes(
          assignment.status,
        )
        const color = statusColors[status]
        const plan = assignment.planStep
        const ownItems = items.filter((item) => item.assignmentId === assignment.id)
        const awaitingPublication =
          plan?.output === 'contribution' &&
          (plan.state === 'running' || plan.state === 'awaiting_publication') &&
          ownItems.some((item) => item.kind === 'result' && item.status === 'preview')
        const reason = assignment.waitReason
        const exchanges = assignment.peerExchanges?.map((exchange) => {
          const recipient = label(exchange.recipient, participants)
          const detailId = exchange.detailAssignmentId
          const rows = (
            <div
              key={exchange.id}
              data-room-peer-exchange={exchange.id}
              className="grid gap-1 text-sm"
            >
              <p
                className={foldPeerExchanges ? 'whitespace-pre-wrap wrap-anywhere' : 'line-clamp-1'}
              >
                {t('peerAsked', { sender: name, recipient })} {clock(exchange.askedAt)}
                {exchange.question && <> · {exchange.question}</>}
              </p>
              {(exchange.replied || exchange.late) && (
                <p
                  className={
                    foldPeerExchanges ? 'whitespace-pre-wrap wrap-anywhere' : 'line-clamp-1'
                  }
                >
                  {t(exchange.late ? 'peerLateReply' : 'peerReplied', { sender: name, recipient })}{' '}
                  {clock(exchange.repliedAt)}
                  {exchange.reply && <> · {exchange.reply}</>}
                </p>
              )}
              {detailId && onOpenAssignment && (
                <Button
                  size="sm"
                  variant="ghost"
                  className="justify-self-start"
                  onClick={() => onOpenAssignment(detailId)}
                >
                  {t('peerDetail')}
                </Button>
              )}
            </div>
          )
          if (!foldPeerExchanges) return rows
          const finished = exchange.replied || exchange.late
          return (
            <details key={exchange.id} open={!finished}>
              <summary className="cursor-pointer text-sm font-medium">
                {t('peerHistory')} · {name} → {recipient} ·{' '}
                {t(exchange.late ? 'peerLate' : finished ? 'peerDone' : 'peerPending')}{' '}
                {clock(exchange.repliedAt ?? exchange.askedAt)}
              </summary>
              {rows}
            </details>
          )
        })
        return (
          <article
            key={assignment.id}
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
            {assignment.planStep && (
              <p className="text-sm text-muted-foreground">
                {routing(`output.${assignment.planStep.output}`)} ·{' '}
                {routing(`step.${assignment.planStep.purpose}`)}
                {awaitingPublication && <> · {routing('awaitingPublication')}</>}
                {assignment.planStep.state === 'stopped' && <> · {routing('planStopped')}</>}
              </p>
            )}
            {assignment.handoff && (
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <span>
                  {t('handoff.source', { purpose: t(`handoff.${assignment.handoff.purpose}`) })}
                </span>
                {[assignment.handoff, ...(assignment.handoff.materials ?? [])].map((ref, index) =>
                  onOpenResultMessage ? (
                    <Button
                      key={ref.resultId}
                      variant="link"
                      size="sm"
                      className="h-auto px-0"
                      onClick={() => onOpenResultMessage(ref.resultId)}
                    >
                      {t('handoff.resultNumber', { number: index + 1 })}
                    </Button>
                  ) : null,
                )}
              </div>
            )}
            {exchanges}
            {reason && localizedReasons.has(reason) && (
              <p className="text-sm text-muted-foreground">{t(`wait.${reason}`)}</p>
            )}
            {ownItems.map((item) =>
              item.kind === 'wait' ? (
                <Fragment key={`${item.id}:${item.version}`}>{renderInlineWait?.(item)}</Fragment>
              ) : (
                <Fragment key={item.id}>
                  <PublishedItem
                    item={item}
                    onOpenFile={onOpenFile}
                    onOpenResultMessage={onOpenResultMessage}
                  />
                  {onHandoff && item.kind === 'result' && (
                    <RoomResultHandoff
                      assignment={assignment}
                      participants={participants ?? []}
                      item={item}
                      items={items}
                      submit={onHandoff}
                    />
                  )}
                </Fragment>
              ),
            )}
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
            {assignment.canFollowup && receive && (
              <RoomCardFollowup
                key={newAttempt ? 'new-attempt' : 'supplement'}
                assignment={assignment}
                name={name}
                newAttempt={newAttempt}
                onFollowup={receive}
              />
            )}
          </article>
        )
      })}
      {receipt?.status && (
        <p
          role="status"
          className="px-3 pb-2 text-xs text-muted-foreground"
          data-room-followup-status={receipt.status}
          data-room-followup-client-request-id={receipt.clientRequestId}
          data-room-followup-assignment-id={
            assignments.some((a) => a.id === receipt.assignmentId)
              ? receipt.assignmentId
              : undefined
          }
        >
          {t(`followup.${receipt.status}`)}
        </p>
      )}
    </li>
  )
}
