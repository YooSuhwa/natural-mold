'use client'

import { useId, useState } from 'react'
import { useTranslations } from 'next-intl'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { useEvaluationAccessCheck } from './skill-evaluation-access'
import { useSkillEvaluationTrialDetail } from '@/lib/hooks/use-skill-evaluations'
import type { JsonValue } from '@/lib/types/json'
import type { SkillEvaluationRun, SkillEvaluationTrial } from '@/lib/types/skill-evaluation'

import { isEvaluationAccessError, useEvaluationFailure } from './skill-evaluation-messages'

const scoreNames = [
  'security',
  'activation',
  'script_execution',
  'workflow_order',
  'error_recovery',
  'skill_execution',
  'skill_efficiency',
] as const

const criterionNames = [
  'ACTION_CORRECT',
  'FACTUALLY_ACCURATE',
  'TASK_ADDRESSED',
  'ACTIONABLE',
  'FORMAT_FOLLOWED',
] as const

function plain(value: JsonValue | undefined) {
  if (value == null) return null
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2)
}

function TrialRecord({
  run,
  trialId,
}: {
  readonly run: SkillEvaluationRun
  readonly trialId: string
}) {
  const t = useTranslations('skill.detailDialog.evaluation.agent')
  const detail = useSkillEvaluationTrialDetail(run, trialId)
  useEvaluationAccessCheck(detail.error)
  if (detail.isLoading) return <p role="status">{t('loading')}</p>
  if (detail.isError) {
    if (isEvaluationAccessError(detail.error)) return <p role="alert">{t('accessLost')}</p>
    return (
      <div role="alert">
        {t('readFailed')}
        <Button variant="link" className="min-h-11" onClick={() => void detail.refetch()}>
          {t('reload')}
        </Button>
      </div>
    )
  }
  if (detail.data?.record_status === 'expired') return <p>{t('expired')}</p>
  if (detail.data?.record_status !== 'available') return <p>{t('unavailableRecord')}</p>
  const { grade, files, record } = detail.data
  return (
    <div className="space-y-3 rounded-lg bg-muted/40 p-3 whitespace-pre-wrap [overflow-wrap:anywhere]">
      {grade?.reason && (
        <div>
          <h5 className="font-medium">{t('reason')}</h5>
          <p>{grade.reason}</p>
        </div>
      )}
      {grade?.criteria && (
        <div>
          <h5 className="font-medium">{t('criteria')}</h5>
          <ul>
            {criterionNames.map((name) => {
              const value = grade.criteria?.[name]
              if (typeof value !== 'boolean') return null
              return (
                <li key={name}>
                  {t(value ? 'trialStatus.passed' : 'trialStatus.failed')} ·{' '}
                  {t(`criterion.${name}`)}
                </li>
              )
            })}
          </ul>
        </div>
      )}
      {files && files.length > 0 && (
        <div>
          <h5 className="font-medium">{t('files')}</h5>
          <ul>
            {files.map((file) => (
              <li key={file.name}>
                {t('fileInfo', { name: file.name, size: file.size_bytes })}
                <span className="block font-mono text-muted-foreground">{file.sha256}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {record?.steps?.length ? (
        <div>
          <h5 className="font-medium">{t('steps')}</h5>
          <ol className="divide-y divide-border">
            {record.steps.map((step) => (
              <li key={step.step_id} className="space-y-1 py-2">
                <p className="font-medium">
                  {t('step', {
                    number: step.step_id,
                    source: t(step.source === 'user' ? 'user' : 'model'),
                  })}
                </p>
                {step.message != null && <p>{plain(step.message)}</p>}
                {step.tool_calls?.map((call) => (
                  <div key={call.tool_call_id}>
                    <p>
                      {t('tool')} · {call.function_name} · {call.tool_call_id}
                    </p>
                    <p className="font-mono">{plain(call.arguments)}</p>
                  </div>
                ))}
                {step.observation?.results?.map((result) => (
                  <div key={result.source_call_id}>
                    <p>
                      {t('observation')} · {result.source_call_id}
                    </p>
                    <p className="font-mono">{plain(result.content)}</p>
                  </div>
                ))}
              </li>
            ))}
          </ol>
        </div>
      ) : null}
    </div>
  )
}

function TrialChecks({ trial }: { readonly trial: SkillEvaluationTrial }) {
  const t = useTranslations('skill.detailDialog.evaluation.agent')
  const verdict = (passed: boolean | null) =>
    t(
      passed === null
        ? 'trialStatus.unmeasured'
        : passed
          ? 'trialStatus.passed'
          : 'trialStatus.failed',
    )
  const scores = scoreNames.filter((name) => trial.scores?.[name] != null)
  return (
    <>
      {(trial.goal_met != null || !!trial.checks?.length) && (
        <ul aria-label={t('checkList')} className="flex flex-wrap gap-x-3 gap-y-1">
          {trial.goal_met != null && <li>{t('goal', { value: verdict(trial.goal_met === 1) })}</li>}
          {trial.checks?.map((check) => (
            <li key={check.check_index}>
              {t('check', {
                number: check.check_index + 1,
                value: check.applicable ? verdict(check.passed) : t('trialStatus.na'),
              })}
            </li>
          ))}
        </ul>
      )}
      {scores.length > 0 && (
        <dl aria-label={t('scoresTitle')} className="grid gap-x-4 gap-y-1 sm:grid-cols-2">
          {scores.map((name) => (
            <div key={name} className="flex justify-between gap-2">
              <dt className="text-muted-foreground">{t(`scores.${name}`)}</dt>
              <dd className="tabular-nums">{trial.scores?.[name]}</dd>
            </div>
          ))}
        </dl>
      )}
    </>
  )
}

export function SkillAgentTrial({
  run,
  trial,
  canEdit,
  expired,
}: {
  readonly run: SkillEvaluationRun
  readonly trial: SkillEvaluationTrial
  readonly canEdit: boolean
  readonly expired: boolean
}) {
  const t = useTranslations('skill.detailDialog.evaluation.agent')
  const failure = useEvaluationFailure()
  const [open, setOpen] = useState(false)
  const detailsId = useId()
  const status =
    trial.status === 'running'
      ? 'running'
      : trial.passed === null
        ? 'unmeasured'
        : trial.passed
          ? 'passed'
          : 'failed'
  const heading = {
    number: trial.case_index + 1,
    repeat: trial.repeat_index + 1,
    arm: t(trial.arm),
  }
  const usage = [
    trial.duration_ms != null && t('duration', { seconds: trial.duration_ms / 1000 }),
    trial.command_count != null && t('commands', { count: trial.command_count }),
    trial.model_calls != null && t('modelCalls', { count: trial.model_calls }),
    trial.tokens_in != null &&
      trial.tokens_out != null &&
      t('tokens', { count: trial.tokens_in + trial.tokens_out }),
    trial.cost_usd != null && t('cost', { value: trial.cost_usd }),
  ].filter(Boolean)
  const action = t(open ? 'closeRecord' : 'record')
  return (
    <li
      className="space-y-2 rounded-lg border border-border p-3 text-caption [overflow-wrap:anywhere]"
      data-testid={`trial-${trial.id}`}
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <h4 className="font-medium">{t('trial', heading)}</h4>
        <Badge variant={status === 'failed' ? 'destructive' : 'secondary'}>
          {t(`trialStatus.${status}`)}
        </Badge>
      </div>
      {trial.reason_code && (
        <p className="break-keep text-status-danger-text">{failure(run, trial)}</p>
      )}
      <TrialChecks trial={trial} />
      {usage.length > 0 && <p className="text-muted-foreground">{usage.join(' · ')}</p>}
      {canEdit &&
        !expired &&
        trial.status !== 'running' &&
        (trial.record_status === 'available' ? (
          <>
            <Button
              type="button"
              variant="outline"
              className="min-h-11 max-w-full whitespace-normal"
              aria-label={t('recordHeading', { ...heading, action })}
              aria-expanded={open}
              aria-controls={detailsId}
              data-testid={`trial-record-${trial.id}`}
              onClick={() => setOpen(!open)}
            >
              {action}
            </Button>
            <div id={detailsId} hidden={!open}>
              {open && <TrialRecord run={run} trialId={trial.id} />}
            </div>
          </>
        ) : (
          <p>{t(trial.record_status === 'expired' ? 'expired' : 'unavailableRecord')}</p>
        ))}
    </li>
  )
}
