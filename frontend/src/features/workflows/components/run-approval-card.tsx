'use client'

import { useState } from 'react'
import Link from 'next/link'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { ApiError } from '@/lib/api/client'
import { hashKey } from '@tanstack/react-query'
import { useRequestDecision } from '@/lib/hooks/use-request-decision'
import { ConfirmRejection } from '@/components/approvals/confirm-rejection'
import type { ApprovalView } from '@/lib/types/approval'
import { redactSensitiveRecord } from '@/lib/chat/sensitive-display'
import { useWorkflowRunApproval } from '@/lib/hooks/use-approvals'
import type { WorkflowRunDetail } from '@/lib/types/workflow'

import { AskAnswerForm } from './ask-answer-form'

export function RunApprovalCard({ run }: { run: WorkflowRunDetail }) {
  const t = useTranslations('workflows.runs')
  const stopped = run.status === 'waiting' || run.status === 'unknown'
  const pending = useWorkflowRunApproval(run.id, run.status, run.current_node, stopped)
  const request = pending.data
  if (!stopped) return null
  if (pending.isError)
    return (
      <Button variant="outline" onClick={() => void pending.refetch()}>
        {t('decideFailed')}
      </Button>
    )
  if (!request || request.workflow_run_id !== run.id || request.status !== 'pending') return null
  if (
    request.kind !== 'business' ||
    request.actions.length !== 1 ||
    !['workflow_approval', 'workflow_unknown_check', 'workflow_ask'].includes(
      request.actions[0].name,
    )
  ) {
    return (
      <section className="moldy-status-surface moldy-status-warn flex flex-col gap-2 rounded-md p-4">
        <h2 className="text-sm font-semibold">{t('toolApprovalTitle')}</h2>
        <p className="text-sm">{t('toolApprovalHint')}</p>
        <Button
          variant="outline"
          size="sm"
          className="self-start"
          render={<Link href="/approvals" />}
        >
          {t('openInbox')}
        </Button>
      </section>
    )
  }
  return (
    <BusinessDecision
      key={hashKey([request])}
      request={request}
      checking={!pending.isFetchedAfterMount || pending.fetchStatus !== 'idle'}
    />
  )
}
function BusinessDecision({ request, checking }: { request: ApprovalView; checking: boolean }) {
  const t = useTranslations('workflows.runs')
  const approval = useTranslations('chat.approval')
  const [answer, setAnswer] = useState('')
  const decide = useRequestDecision(request, checking)
  if (checking) return null
  if (!decide.pending)
    return decide.expired ? (
      <p role="status">
        {approval(decide.invalid ? 'deadlineUnknown' : 'expired')} · {approval('checkingDeadline')}
      </p>
    ) : null
  const clock = (
    <>
      {decide.unconfirmed && <p role="alert">{approval('unconfirmed')}</p>}
      <span role="timer" aria-live="off">
        {approval('expiresIn')} {decide.formatted}
      </span>
    </>
  )
  const action = request.actions[0]
  const raw =
    action.args && typeof action.args === 'object'
      ? redactSensitiveRecord(action.args as Record<string, unknown>)
      : {}
  const args = {
    title: typeof raw.title === 'string' ? raw.title : null,
    body: typeof raw.body === 'string' ? raw.body : null,
  }
  const send = (type: 'approve' | 'reject', message?: string) =>
    decide.submit([message ? { type, message } : { type }], {
      onError: (error) =>
        toast.error(error instanceof ApiError ? error.message : t('decideFailed')),
    })
  const unknownCheck = action?.name === 'workflow_unknown_check'
  if (action?.name === 'workflow_ask') {
    return (
      <section className="moldy-status-surface moldy-status-warn flex flex-col gap-3 rounded-md p-4">
        <h2 className="text-sm font-semibold">{args.title || t('askTitle')}</h2>
        {args.body ? <p className="text-sm whitespace-pre-wrap">{args.body}</p> : null}
        {clock}
        {decide.canChoose('approve') && (
          <AskAnswerForm
            answer={answer}
            setAnswer={setAnswer}
            busy={decide.isPending}
            onAnswer={(text) => send('approve', text)}
          />
        )}
      </section>
    )
  }
  return (
    <section className="moldy-status-surface moldy-status-warn flex flex-col gap-3 rounded-md p-4">
      <h2 className="text-sm font-semibold">{args.title || t('approvalTitle')}</h2>
      {args.body ? <p className="text-sm whitespace-pre-wrap">{args.body}</p> : null}
      <p className="text-xs">{t(unknownCheck ? 'unknownCheckHint' : 'businessApprovalHint')}</p>
      {clock}
      <div className="flex gap-2">
        {decide.canChoose('reject') && (
          <ConfirmRejection
            busy={decide.isPending}
            label={t(unknownCheck ? 'failRun' : 'reject')}
            subject={args.title || t('approvalTitle')}
            reason={unknownCheck ? undefined : decide.rejectionReason}
            endRun={unknownCheck}
            onConfirm={(reason) => send('reject', reason)}
          />
        )}
        {decide.canChoose('approve') && (
          <Button size="sm" disabled={decide.isPending} onClick={() => send('approve')}>
            {t(unknownCheck ? 'retryStep' : 'approve')}
          </Button>
        )}
      </div>
    </section>
  )
}
