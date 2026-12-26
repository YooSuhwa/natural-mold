'use client'

import { createContext, useContext, useMemo, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { ApiError } from '@/lib/api/errors'
import { useGateReviews, useSubmitGateReview } from '@/lib/hooks/use-guardrails'
import { CHAT_GATE_REVIEW, useFeatureEnabled } from '@/lib/hooks/use-feature-settings'
import type { GateReviewItem } from '@/lib/types/guardrails'

const ReviewContext = createContext<{
  userId: string
  conversationId: string
  groups: Map<string, GateReviewItem[]>
} | null>(null)

export function GateReviewScope({
  userId,
  conversationId,
  refreshKey,
  children,
}: {
  userId: string
  conversationId: string
  refreshKey: string | null
  children: ReactNode
}) {
  const optedIn = useFeatureEnabled(CHAT_GATE_REVIEW)
  const query = useGateReviews(userId, conversationId, refreshKey, optedIn)
  const groups = optedIn && query.isSuccess ? query.data : null
  const value = useMemo(
    () => (groups ? { userId, conversationId, groups } : null),
    [userId, conversationId, groups],
  )
  return <ReviewContext.Provider value={value}>{children}</ReviewContext.Provider>
}

export function MessageGateReview({ messageId, wireId }: { messageId?: string; wireId?: string }) {
  const review = useContext(ReviewContext)
  if (!review) return null
  const items =
    (messageId ? review.groups.get(messageId) : undefined) ??
    (wireId ? review.groups.get(wireId) : undefined)
  return items?.map((item) => (
    <ReviewDecision
      key={`${item.audit_event_id}-${item.entity}`}
      item={item}
      userId={review.userId}
      conversationId={review.conversationId}
    />
  ))
}

function ReviewDecision({
  item,
  userId,
  conversationId,
}: {
  item: GateReviewItem
  userId: string
  conversationId: string
}) {
  const t = useTranslations('guardrails.conversationGate')
  const mutation = useSubmitGateReview(userId, conversationId, item)
  const label = t('feedback.detection', {
    entity: t.has(`entity.${item.entity}`) ? t(`entity.${item.entity}`) : item.entity,
    count: item.count,
  })
  return (
    <div role="group" aria-label={label} className="mt-1 flex flex-wrap items-center gap-1 text-xs">
      <span className="text-muted-foreground">{label}</span>
      {[true, false].map((correct) => (
        <Button
          key={String(correct)}
          type="button"
          size="sm"
          variant={correct === item.correct ? 'secondary' : 'ghost'}
          aria-pressed={item.correct === correct}
          disabled={mutation.isPending}
          onClick={() =>
            mutation.mutate(correct, {
              onError: (error) =>
                toast.error(
                  t(
                    error instanceof ApiError && error.code === 'stale_version'
                      ? 'feedback.stale'
                      : 'feedback.failed',
                  ),
                ),
            })
          }
        >
          {t(correct ? 'feedback.correct' : 'feedback.incorrect')}
        </Button>
      ))}
    </div>
  )
}
