'use client'

import { useId, useState } from 'react'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { useEvaluationAccessCheck } from './skill-evaluation-access'
import { useSkillEvaluationReasons } from '@/lib/hooks/use-skill-evaluations'
import type { SkillEvaluationRun } from '@/lib/types/skill-evaluation'
import { EVALUATION_RETENTION_MS, useEvaluationDeadline } from './use-evaluation-deadline'

type ReasonProps = {
  readonly run: SkillEvaluationRun
  readonly caseIndex: number
  readonly hasRepeats: boolean
}

export function SkillEvaluationReasons(props: ReasonProps) {
  const t = useTranslations('skill.detailDialog.evaluation.gradingReasons')
  const [open, setOpen] = useState(false)
  const id = useId()
  const { reasons_expire_at, completed_at } = props.run
  const useCompletedAt = reasons_expire_at === undefined && props.hasRepeats
  const expired = useEvaluationDeadline(
    useCompletedAt ? completed_at : reasons_expire_at,
    useCompletedAt ? EVALUATION_RETENTION_MS : 0,
  )

  if (expired) return <p className="mt-2 text-caption text-muted-foreground">{t('expired')}</p>

  return (
    <div className="mt-2">
      <Button
        type="button"
        variant="outline"
        className="min-h-11"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen(!open)}
      >
        {t(open ? 'hide' : 'show', { number: props.caseIndex + 1 })}
      </Button>
      <div id={id} hidden={!open}>
        {open && <ReasonList {...props} />}
      </div>
    </div>
  )
}

function ReasonList({ run, caseIndex }: ReasonProps) {
  const t = useTranslations('skill.detailDialog.evaluation.gradingReasons')
  const query = useSkillEvaluationReasons(run)
  useEvaluationAccessCheck(query.error)
  if (query.isError) return <p role="alert">{t('failure')}</p>
  if (!query.data) return <p role="status">{t('loading')}</p>
  const items = query.data.filter((item) => item.case_index === caseIndex)
  if (!items.length) return <p className="mt-2 text-body">{t('empty')}</p>
  return (
    <dl className="mt-2 space-y-2 text-body">
      {items.map(({ arm, repeat_index, reason }) => (
        <div key={arm + repeat_index}>
          <dt className="font-medium">{t(arm, { repeat: repeat_index + 1 })}</dt>
          <dd className="whitespace-pre-wrap [overflow-wrap:anywhere]">{reason}</dd>
        </div>
      ))}
    </dl>
  )
}
