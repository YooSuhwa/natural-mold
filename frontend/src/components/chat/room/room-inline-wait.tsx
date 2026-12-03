'use client'

import { useEffect, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { useQueryClient } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import type { RoomTimelineItem } from '@/lib/ag-ui/room-types'
import { approvalsApi } from '@/lib/api/approvals'
import { ApiError } from '@/lib/api/errors'
import { approvalQueryKeys } from '@/lib/query-keys/approvals'
import { RoomWaitAnswerForm, type RoomAnswerHandler } from './room-wait-answer'

interface Props {
  roomId: string
  item: RoomTimelineItem
  load: (signal: AbortSignal) => Promise<RoomTimelineItem | null>
  onAnswer: RoomAnswerHandler
}

type Review =
  | { status: 'closed' | 'loading' | 'unavailable' | 'failed' | 'accepted' }
  | { status: 'review' | 'sending'; item: RoomTimelineItem }

export function RoomInlineWait(props: Props) {
  const { item } = props
  if (item.kind !== 'wait' || !item.assignmentId || item.status !== 'pending' || !item.canDecide)
    return null
  return (
    <PrivateWait
      key={JSON.stringify([props.roomId, item.assignmentId, item.id, item.version])}
      {...props}
    />
  )
}

function PrivateWait({ roomId, item, load, onAnswer }: Props) {
  const t = useTranslations('roomTimeline.inlineDecision')
  const client = useQueryClient()
  const [review, setReview] = useState<Review>({ status: 'closed' })
  const active = useRef<AbortController | null>(null)
  const deciding = useRef(false)
  useEffect(() => () => active.current?.abort(), [])

  function close() {
    active.current?.abort()
    active.current = null
    deciding.current = false
    setReview({ status: 'closed' })
  }

  async function open() {
    active.current?.abort()
    const current = new AbortController()
    active.current = current
    deciding.current = false
    setReview({ status: 'loading' })
    try {
      const fresh = await load(current.signal)
      current.signal.throwIfAborted()
      if (
        fresh?.kind !== 'wait' ||
        !fresh.canDecide ||
        fresh.status !== 'pending' ||
        fresh.id !== item.id ||
        fresh.assignmentId !== item.assignmentId ||
        fresh.version !== item.version ||
        fresh.waitReason !== item.waitReason ||
        (!fresh.answer && !fresh.approval)
      ) {
        setReview({ status: 'unavailable' })
        return
      }
      setReview({ status: 'review', item: fresh })
    } catch (error) {
      if (!current.signal.aborted) setReview({ status: isStale(error) ? 'unavailable' : 'failed' })
    }
  }

  async function decide(type: 'approve' | 'reject') {
    const current = active.current
    if (!current || current.signal.aborted || deciding.current || review.status !== 'review') return
    const { approval } = review.item
    if (
      !approval ||
      approval.approvalId !== item.id ||
      !approval.decisions.some((value) => value === type)
    )
      return
    deciding.current = true
    setReview({ status: 'sending', item: review.item })
    try {
      const result = await approvalsApi.decide(approval.approvalId, [{ type }], current.signal)
      current.signal.throwIfAborted()
      if (
        result.source !== 'room' ||
        result.id !== approval.approvalId ||
        result.room_id !== roomId ||
        result.assignment_id !== item.assignmentId ||
        result.status !== (type === 'approve' ? 'approved' : 'rejected')
      )
        throw new Error('Mismatched room approval confirmation')
      setReview({ status: 'accepted' })
    } catch (error) {
      if (!current.signal.aborted) setReview({ status: isStale(error) ? 'unavailable' : 'failed' })
    } finally {
      if (!current.signal.aborted) {
        deciding.current = false
        void client.invalidateQueries({ queryKey: approvalQueryKeys.all })
      }
    }
  }

  const opened = review.status === 'review' || review.status === 'sending' ? review.item : undefined
  return (
    <section data-room-wait-id={item.id} className="grid gap-2">
      {opened?.answer ? (
        <RoomWaitAnswerForm
          item={opened}
          slot={opened.answer}
          onAnswer={onAnswer}
          onRefresh={() => void open()}
        />
      ) : opened?.approval ? (
        <div className="moldy-muted-panel grid gap-2 p-3">
          <p className="text-sm font-medium">{t(`tools.${opened.approval.tool}`)}</p>
          <div className="flex flex-wrap gap-2">
            {opened.approval.decisions.map((action) => (
              <Button
                key={action}
                type="button"
                size="sm"
                variant={action === 'approve' ? 'default' : 'outline'}
                data-room-action={`inline-room-${action}`}
                disabled={review.status === 'sending'}
                onClick={() => void decide(action)}
              >
                {t(action)}
              </Button>
            ))}
          </div>
        </div>
      ) : null}
      {(review.status === 'loading' ||
        review.status === 'accepted' ||
        review.status === 'unavailable') && (
        <p role="status" className="text-sm text-muted-foreground">
          {t(review.status)}
        </p>
      )}
      {review.status === 'failed' && (
        <p role="alert" className="text-sm text-destructive">
          {t('failed')}
        </p>
      )}
      {review.status === 'closed' || review.status === 'failed' ? (
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="justify-self-start"
          data-room-action="inline-room-decision"
          onClick={() => void open()}
        >
          {t(item.waitReason === 'approval' ? 'reviewTool' : 'answer')}
        </Button>
      ) : (
        (opened || review.status === 'loading') && (
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="justify-self-start"
            disabled={review.status === 'sending'}
            onClick={close}
          >
            {t('close')}
          </Button>
        )
      )}
    </section>
  )
}

function isStale(error: unknown): boolean {
  return error instanceof ApiError && [401, 403, 404, 409].includes(error.status)
}
