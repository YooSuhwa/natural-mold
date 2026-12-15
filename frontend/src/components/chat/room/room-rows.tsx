import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { CornerUpLeftIcon } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import type { RoomRosterEntry, RoomTimelineMessage } from '@/lib/ag-ui/room-types'
import { RoomAuthor } from './room-author'
import { useRoomParticipantLabel } from './room-author-label'
import { RoomRequestCards, type RoomRequestCardsProps } from './room-cards'
import { RoomPublishedText } from './room-published-text'
import { RoomRowActions, type RoomMessageActions } from './room-rows-actions'

export interface RoomMessageRowProps
  extends
    RoomMessageActions,
    Omit<
      RoomRequestCardsProps,
      'requestId' | 'messageId' | 'messageVersion' | 'participants' | 'onOpenResultMessage'
    > {
  roomId: string
  message: RoomTimelineMessage
  participants: readonly RoomRosterEntry[]
  highlighted?: boolean
  replyTarget?: RoomTimelineMessage
  onMention?: (id: string, kind: 'user' | 'agent') => void
  onOpenThread?: (threadId: string) => void
  onJumpMessage?: (id: string) => void
}

export function RoomMessageRow(props: RoomMessageRowProps) {
  return (
    <ProjectedMessage
      key={`${props.roomId}/${props.message.id}/${props.message.version}`}
      {...props}
    />
  )
}

function ProjectedMessage({
  roomId,
  highlighted,
  message,
  participants,
  replyTarget,
  onMention,
  onJumpMessage,
  onOpenThread,
  onReply,
  onEdit,
  onDelete,
  onHide,
  assignments,
  onRequestAgain,
  ...cardActions
}: RoomMessageRowProps) {
  const t = useTranslations('roomTimeline.message')
  const label = useRoomParticipantLabel()
  const [confirmed, setConfirmed] = useState(false)
  const { author } = message
  const identified = author.kind === 'user' || author.kind === 'agent'
  const mine = author.kind === 'user' && author.isSelf
  const tombstone = message.state === 'deleted' || message.state === 'hidden'
  const participant = identified
    ? participants.find((entry) => entry.kind === author.kind && entry.id === author.id)
    : undefined
  const reply = replyTarget && replyTarget.id === message.replyToId ? replyTarget : undefined
  const source = reply && (reply.state === 'posted' || reply.state === 'edited') ? reply : undefined
  const targets = assignments.filter((assignment) => assignment.messageId === message.id)
  const requests = new Set(targets.map((assignment) => assignment.requestId))

  return (
    <article
      aria-current={highlighted ? 'location' : undefined}
      data-moldy-message-id={message.id}
      data-moldy-message-version={message.version}
      data-moldy-message-state={message.state}
      data-moldy-author-id={identified ? author.id : undefined}
      data-moldy-author-kind={author.kind}
      data-room-assignment-id={message.assignmentId ?? undefined}
      data-room-side={mine ? 'self' : 'other'}
      tabIndex={-1}
      className={cn(
        'flex min-w-0 flex-col gap-1 px-1 py-2 focus-visible:ring-2 focus-visible:ring-ring',
        highlighted && 'bg-accent ring-1 ring-inset ring-ring',
        mine ? 'items-end' : 'items-start',
      )}
    >
      <div
        className={cn(
          'flex max-w-full min-w-0 flex-col gap-1.5 sm:max-w-5/6',
          mine ? 'items-end' : 'items-start',
        )}
      >
        <RoomAuthor
          roomId={roomId}
          author={author}
          participant={participant}
          participants={participants}
          onMention={onMention}
        />
        {confirmed ? (
          <p role="status" className="text-xs text-muted-foreground">
            {t('refreshing')}
          </p>
        ) : tombstone ? (
          <p className="border-s-2 border-border ps-2 text-sm text-muted-foreground">
            {t(message.state === 'deleted' ? 'deleted' : 'hidden')}
          </p>
        ) : (
          <>
            {message.replyToId &&
              (source && onJumpMessage ? (
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  data-room-reply-to={source.id}
                  onClick={() => onJumpMessage(source.id)}
                  className="h-auto max-w-full justify-start border-s-2 border-s-border text-start whitespace-normal"
                >
                  <CornerUpLeftIcon aria-hidden="true" />
                  <span className="grid min-w-0 gap-0.5">
                    <span className="truncate text-xs">
                      {t('replyTo', { name: label(source.author, participants) })}
                    </span>
                    {source.body && (
                      <span className="line-clamp-1 text-xs font-normal break-all text-muted-foreground">
                        {source.body}
                      </span>
                    )}
                  </span>
                </Button>
              ) : (
                <p className="text-xs text-muted-foreground">{t('unavailableReply')}</p>
              ))}
            {message.mentions.length > 0 && (
              <ul aria-label={t('recipients')} className="flex min-w-0 flex-wrap gap-1">
                {message.mentions.map((recipient) => (
                  <li
                    key={`${recipient.kind}/${recipient.id}`}
                    data-room-mention-id={recipient.id}
                    className="rounded-md bg-muted px-1.5 py-0.5 text-xs text-foreground"
                  >
                    {t('mention', { name: label(recipient, participants) })}
                  </li>
                ))}
              </ul>
            )}
            {message.automationKind && (
              <p className="text-xs text-muted-foreground">{t(message.automationKind)}</p>
            )}
            {message.body !== null &&
              (author.kind === 'agent' && message.assignmentId ? (
                <div
                  data-room-message-body
                  className="max-w-full min-w-0 rounded-lg bg-muted/65 px-3 py-2 text-sm leading-relaxed"
                >
                  <RoomPublishedText text={message.body} />
                </div>
              ) : (
                <p
                  data-room-message-body
                  className={cn(
                    'max-w-full whitespace-pre-wrap wrap-anywhere rounded-lg px-3 py-2 text-sm leading-relaxed',
                    mine ? 'bg-primary text-primary-foreground' : 'bg-muted/65',
                  )}
                >
                  {message.body}
                </p>
              ))}
            {message.state === 'edited' && (
              <span className="text-xs text-muted-foreground">{t('edited')}</span>
            )}
            {onOpenThread && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                data-room-action="thread"
                onClick={() => onOpenThread(message.threadId)}
              >
                {t('openThread')}
              </Button>
            )}
            <RoomRowActions
              message={message}
              onReply={onReply}
              onEdit={onEdit}
              onDelete={onDelete}
              onHide={onHide}
              onConfirmed={() => setConfirmed(true)}
            />
          </>
        )}
      </div>
      {Array.from(requests, (requestId) => (
        <RoomRequestCards
          key={requestId}
          requestId={requestId}
          messageId={message.id}
          messageVersion={message.version}
          onOpenResultMessage={onJumpMessage}
          onRequestAgain={mine && message.state === 'edited' ? onRequestAgain : undefined}
          participants={participants}
          assignments={targets}
          {...cardActions}
        />
      ))}
    </article>
  )
}
