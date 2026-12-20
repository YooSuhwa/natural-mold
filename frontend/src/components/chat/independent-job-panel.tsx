'use client'

import Link from 'next/link'
import { describeTool } from '@/lib/display/tool-labels'
import { useEffect, useState } from 'react'
import { useTaskApprovals } from '@/lib/hooks/use-approvals'
import {
  useCancelIndependentJob,
  useIndependentJobProgress,
  useRefreshIndependentJobs,
} from '@/lib/hooks/use-independent-chat-jobs'
import { useTranslations } from 'next-intl'

import { ApprovalRequestCard } from '@/components/approvals/approval-request-card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  isOpenIndependentJob,
  type IndependentChatJob,
  type IndependentJobList,
} from '@/lib/types/independent-chat-job'
import { IndependentJobForm } from './independent-job-form'

function chatHref(agentId: string, conversationId: string) {
  return `/agents/${encodeURIComponent(agentId)}/conversations/${encodeURIComponent(conversationId)}`
}

function StopJob({
  job,
  onJob,
}: {
  job: IndependentChatJob
  onJob: (job: IndependentChatJob) => void
}) {
  const t = useTranslations('chat.independentJobs')
  const cancel = useCancelIndependentJob(job, onJob)
  return (
    <>
      {isOpenIndependentJob(job) && job.status !== 'canceling' && (
        <Button
          type="button"
          size="xs"
          variant="ghost"
          disabled={cancel.isPending}
          onClick={() => cancel.mutate()}
        >
          {t('stopJob')}
        </Button>
      )}
      {cancel.isError && (
        <span role="alert" className="text-destructive">
          {t('cancelFailed')}
        </span>
      )}
    </>
  )
}

function JobProgress({ job }: { job: IndependentChatJob }) {
  const t = useTranslations('chat.independentJobs')
  const catalog = useTranslations('tool.catalog')
  const progress = useIndependentJobProgress(job, true)
  if (progress.isPending) {
    return <p className="text-xs text-muted-foreground">{t('progressLoading')}</p>
  }
  if (progress.isError) {
    return (
      <p role="alert" className="text-xs text-destructive">
        {t('progressFailed')}
      </p>
    )
  }
  const { steps, step_count: count, answer } = progress.data
  return (
    <div className="w-full space-y-1 pb-1 text-xs">
      <p className="text-muted-foreground">
        {count > 0
          ? t('steps', {
              count,
              names: steps.map((key) => describeTool(key, catalog).display_name).join(', '),
            })
          : t('noSteps')}
      </p>
      {answer && (
        <div>
          <p className="font-medium">{t('answer')}</p>
          <p className="whitespace-pre-wrap break-words">{answer}</p>
        </div>
      )}
    </div>
  )
}

function JobTime({ job }: { job: IndependentChatJob }) {
  const t = useTranslations('chat.activity')
  const running = isOpenIndependentJob(job)
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    if (!running || !job.created_at) return
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [running, job.created_at])
  const start = Date.parse(job.created_at ?? '')
  const end = running ? now : Date.parse(job.ended_at ?? '')
  if (!Number.isFinite(end - start) || end < start) return null
  const seconds = Math.floor((end - start) / 1000)
  return (
    <span role="timer" aria-live="off" className="text-xs tabular-nums text-muted-foreground">
      {seconds < 60
        ? t('durationSeconds', { count: seconds })
        : t('durationMinutesSeconds', { minutes: Math.floor(seconds / 60), seconds: seconds % 60 })}
    </span>
  )
}

function repeatedJobNumbers(jobs: IndependentChatJob[]) {
  const groups = new Map<string, string[]>()
  for (const job of jobs) {
    const ids = groups.get(job.child_agent_name) ?? []
    ids.push(job.id)
    groups.set(job.child_agent_name, ids)
  }
  const numbers = new Map<string, number>()
  for (const ids of groups.values()) {
    if (ids.length > 1) ids.forEach((id, index) => numbers.set(id, ids.length - index))
  }
  return numbers
}

function JobRow({
  job,
  number,
  onJob,
}: {
  job: IndependentChatJob
  number?: number
  onJob: (job: IndependentChatJob) => void
}) {
  const t = useTranslations('chat.independentJobs')
  const [expanded, setExpanded] = useState(false)
  const action =
    job.status === 'waiting_for_approval'
      ? 'openApproval'
      : job.status === 'completed'
        ? 'openResult'
        : 'openJob'
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-1 py-1 text-sm">
      <span className="min-w-0 font-medium [overflow-wrap:anywhere]">{job.child_agent_name}</span>
      {number && <Badge variant="outline">{t('jobNumber', { number })}</Badge>}
      {job.task_title && <span className="min-w-0 [overflow-wrap:anywhere]">{job.task_title}</span>}
      {job.origin === 'agent' && <Badge variant="outline">{t('originAgent')}</Badge>}
      <JobTime job={job} />
      <span>{t(`status.${job.status}`)}</span>
      {job.parent_agent_id !== job.child_agent_id && (
        <Link
          className="text-primary-strong-text underline"
          prefetch={false}
          href={chatHref(job.child_agent_id, job.child_conversation_id)}
        >
          {t(action)}
        </Link>
      )}
      {job.reason_code === 'independent_runtime_unavailable' && (
        <span className="text-muted-foreground">{t('runtimeUnavailable')}</span>
      )}
      {job.parent_agent_id !== job.child_agent_id && <StopJob job={job} onJob={onJob} />}
      <Button
        type="button"
        size="xs"
        variant="ghost"
        aria-expanded={expanded}
        onClick={() => setExpanded((value) => !value)}
      >
        {expanded ? t('hideProgress') : t('showProgress')}
      </Button>
      {expanded && <JobProgress job={job} />}
    </li>
  )
}

const SUMMARY_GROUPS = [
  { key: 'completed', statuses: ['completed'] },
  { key: 'waiting', statuses: ['waiting_for_approval'] },
  { key: 'reply', statuses: ['waiting_for_reply'] },
  { key: 'decision', statuses: ['waiting_for_decision'] },
  { key: 'running', statuses: ['running', 'canceling'] },
  { key: 'queued', statuses: ['queued'] },
  { key: 'failed', statuses: ['failed', 'needs_review'] },
  { key: 'canceled', statuses: ['canceled'] },
] as const satisfies readonly {
  key: string
  statuses: readonly IndependentChatJob['status'][]
}[]

function JobSummary({ jobs }: { jobs: IndependentChatJob[] }) {
  const t = useTranslations('chat.independentJobs')
  const parts = SUMMARY_GROUPS.flatMap(({ key, statuses }) => {
    const count = jobs.filter((job) =>
      (statuses as readonly IndependentChatJob['status'][]).includes(job.status),
    ).length
    return count > 0 ? [t(`summary.${key}`, { count })] : []
  })
  return (
    <p role="status" className="text-xs text-muted-foreground">
      {parts.join(' · ')}
    </p>
  )
}

function TaskApprovals({
  conversationId,
  jobs,
}: {
  conversationId: string
  jobs: IndependentChatJob[]
}) {
  const t = useTranslations('chat.independentJobs')
  const waiting = jobs.some((job) => job.status === 'waiting_for_approval')
  const approvals = useTaskApprovals(conversationId, waiting)
  const refreshJobs = useRefreshIndependentJobs(conversationId)
  const requests =
    waiting &&
    approvals.isSuccess &&
    approvals.isFetchedAfterMount &&
    approvals.fetchStatus !== 'paused'
      ? approvals.data.items
      : []
  if (requests.length === 0) return null
  return (
    <div className="border-t px-4 py-2">
      <h2 className="text-sm font-medium">{t('needsApproval')}</h2>
      <ul className="mt-2 space-y-3">
        {requests.map((request) => {
          const job = jobs.find((item) => item.child_conversation_id === request.conversation_id)
          return (
            <li key={request.id}>
              <ApprovalRequestCard
                request={request}
                title={
                  job
                    ? [job.child_agent_name, job.task_title].filter(Boolean).join(' · ')
                    : undefined
                }
                conversationLink={
                  job ? chatHref(job.child_agent_id, job.child_conversation_id) : undefined
                }
                onDecided={refreshJobs}
              />
            </li>
          )
        })}
      </ul>
    </div>
  )
}

export function IndependentJobPanel({
  conversationId,
  runId,
  list,
  onJob,
}: {
  conversationId: string
  runId: string | null
  list: IndependentJobList
  onJob: (job: IndependentChatJob) => void
}) {
  const t = useTranslations('chat.independentJobs')
  if (list.parent_job) {
    const parent = list.parent_job
    if (parent.child_conversation_id !== conversationId) return null
    return (
      <div className="flex items-center gap-3 border-b px-4 py-1.5 text-sm">
        <span>{t(`status.${parent.status}`)}</span>
        <Link
          prefetch={false}
          className="text-primary-strong-text underline"
          href={chatHref(parent.parent_agent_id, parent.parent_conversation_id)}
        >
          {t('openParent')}
        </Link>
        <StopJob job={parent} onJob={onJob} />
      </div>
    )
  }
  const jobs = list.jobs.filter((job) => job.parent_conversation_id === conversationId)
  const numbers = repeatedJobNumbers(jobs)
  const canStart = list.enabled && runId !== null && list.targets.length > 0
  if (!canStart && !jobs.length) {
    return list.enabled && runId ? (
      <p className="border-b px-4 py-1 text-xs text-muted-foreground">{t('noTarget')}</p>
    ) : null
  }
  return (
    <section aria-label={t('jobs')} className="max-h-[50vh] shrink-0 overflow-y-auto border-b">
      <div className="max-h-40 overflow-y-auto px-4 py-2">
        <div className="flex items-center justify-between gap-2">
          {jobs.length > 0 && <h2 className="text-sm font-medium">{t('jobs')}</h2>}
          {canStart && (
            <IndependentJobForm
              key={runId}
              conversationId={conversationId}
              runId={runId}
              targets={list.targets}
              onJob={onJob}
            />
          )}
        </div>
        {jobs.length > 0 && (
          <>
            <JobSummary jobs={jobs} />
            <ul>
              {jobs.map((job) => (
                <JobRow key={job.id} job={job} number={numbers.get(job.id)} onJob={onJob} />
              ))}
            </ul>
          </>
        )}
      </div>
      <TaskApprovals conversationId={conversationId} jobs={jobs} />
    </section>
  )
}
