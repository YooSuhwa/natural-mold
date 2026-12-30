'use client'

import Link from 'next/link'
import { useTranslations } from 'next-intl'

import { Badge } from '@/components/ui/badge'
import { Skeleton } from '@/components/ui/skeleton'
import type { TriggerRun } from '@/lib/types'

import { RunStopJudgement } from './stop-condition'
import { TriggerFailure } from './trigger-stop-reason'

interface ScheduleRunListLabels {
  runNow: string
  scheduled: string
  openConversation: string
  empty: string
}

type ScheduleRun = TriggerRun & { reason_code?: string | null }

interface ScheduleRunListProps {
  runs: ScheduleRun[] | undefined
  loading: boolean
  labels: ScheduleRunListLabels
  formatDate: (value: string | null) => string
}

export function ScheduleRunList({ runs, loading, labels, formatDate }: ScheduleRunListProps) {
  const t = useTranslations('scheduleCenter.history.status')
  if (loading) {
    return (
      <div className="space-y-2">
        {Array.from({ length: 3 }).map((_, i) => (
          <Skeleton key={i} className="h-12 w-full" />
        ))}
      </div>
    )
  }

  if (!runs || runs.length === 0) {
    return <p className="text-sm text-muted-foreground">{labels.empty}</p>
  }

  return (
    <div className="space-y-2">
      {runs.map((run) => (
        <div key={run.id} className="rounded-lg border p-3 text-sm">
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <Badge variant={run.status === 'success' ? 'default' : 'secondary'}>
                {t(run.status)}
              </Badge>
              <span className="text-xs text-muted-foreground">
                {run.source === 'run_now' ? labels.runNow : labels.scheduled}
              </span>
            </div>
            <span className="text-xs text-muted-foreground">{formatDate(run.started_at)}</span>
          </div>
          <div className="mt-2 flex flex-wrap gap-2 text-xs text-muted-foreground">
            {run.duration_ms !== null ? <span>{run.duration_ms}ms</span> : null}
            {run.conversation_id ? (
              <Link
                href={`/agents/${run.agent_id}/conversations/${run.conversation_id}`}
                className="text-primary-strong-text hover:underline"
              >
                {labels.openConversation}
              </Link>
            ) : null}
          </div>
          {run.output_preview ? (
            <p className="mt-2 line-clamp-3 rounded-md bg-muted/50 p-2 text-xs text-muted-foreground">
              {run.output_preview}
            </p>
          ) : null}
          <div className="mt-2 space-y-1 empty:hidden">
            <RunStopJudgement run={run} />
            <TriggerFailure reasonCode={run.reason_code} error={run.error_message} />
          </div>
        </div>
      ))}
    </div>
  )
}
