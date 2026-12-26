'use client'

import { useState } from 'react'
import { ThumbsDown, ThumbsUp } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { useEvaluationMessage } from './skill-evaluation-messages'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import {
  useDeleteSkillCaseFeedback,
  useUpsertSkillCaseFeedback,
} from '@/lib/hooks/use-skill-evaluations'
import type {
  SkillCaseFeedback,
  SkillCaseFeedbackVerdict,
  SkillEvaluationKind,
} from '@/lib/types/skill-evaluation'

export function SkillCaseFeedbackControls({
  skillId,
  kind = 'answer',
  evaluationSetId,
  runId,
  caseIndex,
  mine,
}: {
  readonly kind?: SkillEvaluationKind
  readonly skillId: string
  readonly evaluationSetId: string
  readonly runId: string
  readonly caseIndex: number
  readonly mine: SkillCaseFeedback | null
}) {
  const t = useTranslations('skill.detailDialog.evaluation.caseFeedback')
  const message = useEvaluationMessage()
  const upsert = useUpsertSkillCaseFeedback(skillId, evaluationSetId, runId, kind)
  const remove = useDeleteSkillCaseFeedback(skillId, evaluationSetId, runId, kind)
  const [comment, setComment] = useState('')
  const [commentOpen, setCommentOpen] = useState(false)
  const isPending = upsert.isPending || remove.isPending

  function toggleComment(): void {
    if (!commentOpen) setComment(mine?.comment ?? '')
    setCommentOpen((open) => !open)
  }

  function submit(verdict: SkillCaseFeedbackVerdict): void {
    if (isPending) return
    if (remove.isError) remove.reset()
    if (upsert.isError) upsert.reset()
    if (mine?.verdict === verdict && !commentOpen) {
      remove.mutate(caseIndex)
      return
    }
    const nextComment = commentOpen ? comment.trim() || null : (mine?.comment ?? null)
    upsert.mutate(
      {
        case_index: caseIndex,
        verdict,
        comment: nextComment,
      },
      {
        onSuccess: () => {
          setComment('')
          setCommentOpen(false)
        },
      },
    )
  }

  return (
    <div className="mt-2" data-testid={`case-feedback-${caseIndex}`}>
      <div className="flex flex-wrap items-center gap-1">
        <span className="text-xs text-muted-foreground">{t('prompt')}</span>
        <Button
          type="button"
          size="sm"
          variant={mine?.verdict === 'agree' ? 'secondary' : 'ghost'}
          className="min-h-11 min-w-11"
          aria-pressed={mine?.verdict === 'agree'}
          disabled={isPending}
          onClick={() => submit('agree')}
          aria-label={t('agree', { number: caseIndex + 1 })}
          data-testid={`case-feedback-agree-${caseIndex}`}
        >
          <ThumbsUp className="size-3.5" />
        </Button>
        <Button
          type="button"
          size="sm"
          variant={mine?.verdict === 'disagree' ? 'secondary' : 'ghost'}
          className="min-h-11 min-w-11"
          aria-pressed={mine?.verdict === 'disagree'}
          disabled={isPending}
          onClick={() => submit('disagree')}
          aria-label={t('disagree', { number: caseIndex + 1 })}
          data-testid={`case-feedback-disagree-${caseIndex}`}
        >
          <ThumbsDown className="size-3.5" />
        </Button>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          disabled={isPending}
          className="min-h-11"
          aria-expanded={commentOpen}
          onClick={toggleComment}
        >
          {commentOpen ? t('commentClose') : t('commentOpen')}
        </Button>
      </div>
      {(upsert.isError || remove.isError) && (
        <p role="alert">{message(upsert.error ?? remove.error, 'feedback_error')}</p>
      )}
      {commentOpen ? (
        <Textarea
          className="mt-1"
          value={comment}
          onChange={(event) => setComment(event.target.value)}
          aria-label={t('commentPlaceholder')}
          placeholder={t('commentPlaceholder')}
          rows={2}
          maxLength={2000}
          data-testid={`case-feedback-comment-${caseIndex}`}
        />
      ) : null}
      {mine?.comment ? (
        <p className="mt-1 rounded-lg bg-muted/40 p-2 text-xs">{mine.comment}</p>
      ) : null}
    </div>
  )
}
