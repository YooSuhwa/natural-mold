'use client'

import { useTranslations } from 'next-intl'
import { CirclePauseIcon } from 'lucide-react'

import type { AgentTrigger, TriggerRun } from '@/lib/types'

function StopLine({ text }: { text: string }) {
  return (
    <p className="flex items-start gap-1 text-xs break-keep text-foreground">
      <CirclePauseIcon className="mt-0.5 size-3 shrink-0 text-status-info" aria-hidden="true" />
      <span className="min-w-0 wrap-anywhere">{text}</span>
    </p>
  )
}

export function ScheduleStopCondition({
  trigger,
}: {
  trigger: Pick<AgentTrigger, 'stop_condition' | 'stop_reason'>
}) {
  const t = useTranslations('agent.schedule.stopCondition')
  if (!trigger.stop_condition && !trigger.stop_reason) return null
  return (
    <div className="space-y-1">
      {trigger.stop_condition ? (
        <p className="line-clamp-2 text-xs break-keep wrap-anywhere text-muted-foreground">
          {t('value', { condition: trigger.stop_condition })}
        </p>
      ) : null}
      {trigger.stop_reason ? <StopLine text={t('met', { reason: trigger.stop_reason })} /> : null}
    </div>
  )
}

export function RunStopJudgement({ run }: { run: Pick<TriggerRun, 'stop_reason' | 'source'> }) {
  const t = useTranslations('agent.schedule.stopCondition')
  if (!run.stop_reason) return null
  return (
    <StopLine
      text={t(run.source === 'run_now' ? 'judgedManual' : 'judged', { reason: run.stop_reason })}
    />
  )
}
