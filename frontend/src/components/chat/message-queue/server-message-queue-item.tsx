'use client'

import { useEffect, useRef, useState } from 'react'
import { QueueItemPrimitive, type AppendMessage } from '@assistant-ui/react'
import {
  ArrowDownIcon,
  ArrowUpIcon,
  EllipsisIcon,
  FastForwardIcon,
  PencilIcon,
  Trash2Icon,
  XIcon,
} from 'lucide-react'

import { StatusChip } from '@/components/shared/status-chip'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { useServerMessageQueueController } from '@/lib/chat/message-queue/server-message-queue-context'
import type { MessageQueueLabels } from './server-message-queue-panel'

function editedMessage(text: string): AppendMessage {
  return {
    role: 'user',
    content: [{ type: 'text', text }],
    attachments: [],
    createdAt: new Date(),
    parentId: null,
    sourceId: null,
    runConfig: {},
    metadata: { custom: {} },
  }
}

export function ServerMessageQueueItem({
  id,
  text,
  labels,
  previousId,
  nextId,
  actions,
  apply,
  sameRunLabel,
  allowRestart = true,
  allowEdit = true,
  sourceLabel,
  connection,
}: {
  readonly id: string
  readonly text: string
  readonly labels: MessageQueueLabels
  readonly previousId?: string
  readonly nextId?: string
  readonly apply?: () => Promise<void>
  readonly sameRunLabel?: string
  readonly allowRestart?: boolean
  readonly allowEdit?: boolean
  readonly sourceLabel?: string
  readonly actions: 'runtime' | 'server' | 'promoted'
  readonly connection?: { readonly waiting: boolean; readonly label: string }
}) {
  const controller = useServerMessageQueueController()
  const [editing, setEditing] = useState(false)
  const [steerArmed, setSteerArmed] = useState(false)
  const [moreOpen, setMoreOpen] = useState(false)
  const [applying, setApplying] = useState(false)
  const [draft, setDraft] = useState(text)
  const editor = useRef<HTMLTextAreaElement>(null)
  useEffect(() => {
    if (editing && allowEdit) editor.current?.focus()
  }, [editing, allowEdit])
  const save = async (button: HTMLButtonElement) => {
    const trimmed = draft.trim()
    if (!trimmed) return
    if (!allowEdit) return
    await controller.edit(id, editedMessage(trimmed))
    const outcome = controller.getSnapshot().lastOperation
    if (outcome.kind !== 'failed' || outcome.requestId !== id) {
      setEditing(false)
    } else if (document.activeElement === button || document.activeElement === document.body) {
      editor.current?.focus()
    }
  }
  const confirmSteer = (
    <Button
      type="button"
      size="sm"
      aria-label={labels.sendNow}
      data-moldy-queue-send-now={id}
      onClick={
        actions === 'server'
          ? () => {
              setSteerArmed(false)
              void controller.move(id, { lane: 'steer', insertAfter: null })
            }
          : undefined
      }
    >
      <FastForwardIcon className="size-3.5" />
      {labels.sendNow}
    </Button>
  )

  return (
    <li
      className="moldy-muted-panel flex flex-wrap items-start gap-2 px-2.5 py-2"
      data-moldy-queue-item={id}
    >
      <div className="min-w-0 flex-1">
        {editing && allowEdit ? (
          <textarea
            ref={editor}
            value={draft}
            aria-label={labels.edit}
            className="min-h-10 w-full resize-y rounded-md border border-input bg-background px-2 py-1.5 text-sm outline-hidden"
            onChange={(event) => setDraft(event.currentTarget.value)}
          />
        ) : sourceLabel ? (
          <div className="flex flex-col items-start gap-1">
            <Badge variant="outline" data-moldy-queue-source={id}>
              {sourceLabel}
            </Badge>
            <span className="line-clamp-2 text-sm text-foreground">{text}</span>
          </div>
        ) : actions === 'runtime' ? (
          <QueueItemPrimitive.Text className="line-clamp-2 text-sm text-foreground" />
        ) : (
          <span className="line-clamp-2 text-sm text-foreground">{text}</span>
        )}
        {connection && !(editing && allowEdit) ? (
          connection.waiting ? (
            <span className="mt-1 inline-flex" data-moldy-queue-connection-wait={id}>
              <StatusChip variant="needs_connection" label={connection.label} />
            </span>
          ) : (
            <p className="mt-1 text-xs text-muted-foreground break-keep">{connection.label}</p>
          )
        ) : null}
      </div>
      <div className="flex shrink-0 items-center gap-1">
        {editing && allowEdit ? (
          <>
            <Button type="button" size="sm" onClick={(event) => void save(event.currentTarget)}>
              {labels.save}
            </Button>
            <Button
              type="button"
              size="icon-sm"
              variant="ghost"
              aria-label={labels.cancelEdit}
              onClick={() => {
                setDraft(text)
                setEditing(false)
              }}
            >
              <XIcon className="size-3.5" />
            </Button>
          </>
        ) : (
          <>
            {sourceLabel || connection?.waiting || (!apply && !allowRestart) ? null : actions !==
                'promoted' && !steerArmed ? (
              <Button
                type="button"
                size="sm"
                variant="secondary"
                aria-label={labels.steer}
                data-moldy-queue-steer={id}
                onClick={() => setSteerArmed(true)}
              >
                <FastForwardIcon className="size-3.5" />
                {labels.steerAction}
              </Button>
            ) : actions !== 'promoted' ? (
              <>
                {apply && (
                  <Button
                    type="button"
                    size="sm"
                    data-moldy-queue-apply-same-run={id}
                    disabled={applying}
                    onClick={async () => {
                      setApplying(true)
                      try {
                        await apply()
                      } finally {
                        setApplying(false)
                        setSteerArmed(false)
                      }
                    }}
                  >
                    {sameRunLabel}
                  </Button>
                )}
                {allowRestart &&
                  !applying &&
                  (actions === 'runtime' ? (
                    <QueueItemPrimitive.Steer asChild>{confirmSteer}</QueueItemPrimitive.Steer>
                  ) : (
                    confirmSteer
                  ))}
                <Button
                  type="button"
                  size="icon-sm"
                  variant="ghost"
                  aria-label={labels.cancelSteer}
                  onClick={() => setSteerArmed(false)}
                >
                  <XIcon className="size-3.5" />
                </Button>
              </>
            ) : null}
            <Button
              type="button"
              size="icon-sm"
              variant="ghost"
              className="pointer-coarse:size-11"
              aria-label={labels.moreActions}
              aria-expanded={moreOpen}
              onClick={() => setMoreOpen((value) => !value)}
            >
              <EllipsisIcon className="size-3.5" />
            </Button>
          </>
        )}
      </div>
      {!(editing && allowEdit) && moreOpen ? (
        <div
          role="group"
          aria-label={labels.moreActions}
          className="flex basis-full flex-wrap justify-end gap-1 border-t border-border/50 pt-1.5"
        >
          {sourceLabel || !allowEdit ? null : (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              data-moldy-queue-edit={id}
              onClick={() => {
                setMoreOpen(false)
                setEditing(true)
              }}
            >
              <PencilIcon />
              {labels.edit}
            </Button>
          )}
          <Button
            type="button"
            size="sm"
            variant="ghost"
            disabled={!previousId}
            data-moldy-queue-move-up={id}
            onClick={() =>
              previousId && void controller.move(id, { lane: 'queue', insertBefore: previousId })
            }
          >
            <ArrowUpIcon />
            {labels.moveUp}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            disabled={!nextId}
            data-moldy-queue-move-down={id}
            onClick={() =>
              nextId && void controller.move(id, { lane: 'queue', insertAfter: nextId })
            }
          >
            <ArrowDownIcon />
            {labels.moveDown}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="text-destructive hover:text-destructive"
            data-moldy-queue-remove={id}
            onClick={() => void controller.remove(id)}
          >
            <Trash2Icon />
            {labels.remove}
          </Button>
        </div>
      ) : null}
    </li>
  )
}
