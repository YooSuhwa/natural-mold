'use client'

import { useLocale, useTranslations } from 'next-intl'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  isActiveEvaluation,
  useSkillEvaluationCaseFeedback,
  useSkillEvaluationTrials,
} from '@/lib/hooks/use-skill-evaluations'
import type { JsonObject } from '@/lib/types/json'
import type {
  SkillCaseValue,
  SkillEvaluationRun,
  SkillEvaluationTrial,
} from '@/lib/types/skill-evaluation'

import { formatDisplayDateTime } from '@/lib/utils/display-format'

import { SkillAgentTrial } from './skill-agent-trial'
import { SkillBenchmarkPanel } from './skill-benchmark-panel'
import { draftCase } from '@/lib/skill-case-draft'
import { SkillCaseFeedbackControls } from './skill-case-feedback-controls'
import {
  evaluationCostState,
  isEvaluationAccessError,
  useEvaluationFailure,
} from './skill-evaluation-messages'
import { EVALUATION_RETENTION_MS, useEvaluationDeadline } from './use-evaluation-deadline'

function trialPriority(trial: SkillEvaluationTrial) {
  return trial.status === 'running' ? 2 : trial.passed === true ? 3 : trial.passed === false ? 0 : 1
}

function TrialUsage({ run }: { readonly run: SkillEvaluationRun }) {
  const t = useTranslations('skill.detailDialog.evaluation.agent')
  const usage = run.usage
  if (!usage) return null
  const partial = usage.measurement_state === 'partial'
  const calls = usage.model_calls ?? usage.known_model_calls
  const incoming = usage.tokens_in ?? usage.known_tokens_in
  const outgoing = usage.tokens_out ?? usage.known_tokens_out
  const cost = usage.exact_cost_usd ?? usage.cost_usd
  const knownCost = cost ?? usage.known_cost_usd?.toFixed(8)
  const lines = [
    calls != null && t('modelCalls', { count: calls }),
    incoming != null && outgoing != null && (usage.tokens_measured !== false || partial)
      ? t('tokens', { count: incoming + outgoing })
      : usage.tokens_measured === false && t('tokensUnavailable'),
    knownCost != null && t('cost', { value: String(knownCost) }),
    evaluationCostState(run) === 'pending' && t('costPending'),
  ].filter(Boolean)
  return (
    <div className="space-y-1 rounded-lg bg-muted/40 p-3 text-caption">
      <h4 className="font-medium">{t(partial ? 'partialUsage' : 'usage')}</h4>
      <p className="tabular-nums">{lines.join(' · ')}</p>
    </div>
  )
}

function AgentCaseResults({
  run,
  cases,
  canEdit,
}: {
  readonly run: SkillEvaluationRun
  readonly cases: readonly SkillCaseValue[]
  readonly canEdit: boolean
}) {
  const t = useTranslations('skill.detailDialog.evaluation.agent')
  const editable = canEdit && run.status === 'completed'
  const feedback = useSkillEvaluationCaseFeedback(
    editable ? run.skill_id : null,
    run.evaluation_set_id,
    run.id,
    'agent',
  )
  if (isActiveEvaluation(run) || !run.case_indexes?.length) return null
  return (
    <section className="space-y-2">
      <h4 className="font-medium">{t(editable ? 'feedback' : 'choices')}</h4>
      {feedback.isError && (
        <p role="alert">
          {t(isEvaluationAccessError(feedback.error) ? 'accessLost' : 'readFailed')}
        </p>
      )}
      {run.case_indexes.map((index) => {
        const result = run.case_results?.find(
          (value): value is JsonObject =>
            typeof value === 'object' &&
            value !== null &&
            !Array.isArray(value) &&
            'case_index' in value &&
            value.case_index === index,
        )
        const item = cases[index] == null ? null : draftCase(cases[index])
        return (
          <div key={index} className="rounded-lg border border-border p-3 text-caption">
            <p className="font-medium">
              {t('case', { number: index + 1 })}
              {item?.negative ? ' · ' + t('negative') : ''}
            </p>
            {item && <p className="line-clamp-3 whitespace-pre-wrap">{item.input.text}</p>}
            {(['with_skill', 'without_skill'] as const).map((arm) => {
              const rate = result?.[`${arm}_pass_rate`]
              if (typeof rate !== 'number') return null
              return (
                <p key={arm}>
                  {t('caseRate', { arm: t(arm), rate: Math.round(rate * 1000) / 10 })}
                </p>
              )
            })}
            {editable && result && !isEvaluationAccessError(feedback.error) && (
              <SkillCaseFeedbackControls
                skillId={run.skill_id}
                runId={run.id}
                evaluationSetId={run.evaluation_set_id}
                kind="agent"
                caseIndex={index}
                mine={feedback.data?.find((item) => item.case_index === index) ?? null}
              />
            )}
          </div>
        )
      })}
    </section>
  )
}

export function SkillAgentEvaluationDetail({
  run,
  canEdit,
  currentSkillContentHash,
  cases,
}: {
  readonly run: SkillEvaluationRun
  readonly canEdit: boolean
  readonly currentSkillContentHash?: string | null
  readonly cases: readonly SkillCaseValue[]
}) {
  const t = useTranslations('skill.detailDialog.evaluation')
  const a = useTranslations('skill.detailDialog.evaluation.agent')
  const failure = useEvaluationFailure()
  const locale = useLocale()
  const query = useSkillEvaluationTrials(run)
  const expired = useEvaluationDeadline(run.completed_at, EVALUATION_RETENTION_MS)
  const trials = (query.data ?? [])
    .filter((trial) => trial.run_id === run.id)
    .sort((lhs, rhs) => trialPriority(lhs) - trialPriority(rhs))
  const cause = failure(run)
  const denied = isEvaluationAccessError(query.error)
  const valid = run.benchmark?.valid
  const total = run.benchmark?.requested
  const baseline = run.summary?.without_skill
  const baselineCounts =
    typeof baseline === 'object' &&
    baseline !== null &&
    'passed_count' in baseline &&
    'failed_count' in baseline
      ? baseline
      : null
  const negatives =
    typeof run.benchmark?.negative_count === 'number'
      ? run.benchmark.negative_count
      : run.case_indexes?.filter(
          (index) => cases[index] != null && draftCase(cases[index]).negative,
        ).length
  const missing = run.benchmark?.missing
  const passed = run.summary?.passed_count
  const failed = run.summary?.failed_count
  const rate = run.summary?.pass_rate
  const stale =
    currentSkillContentHash &&
    run.skill_content_hash &&
    currentSkillContentHash !== run.skill_content_hash
  const warnings = denied
    ? []
    : trials.filter((trial) => trial.passed !== true && trial.status !== 'running')
  return (
    <section
      data-testid="agent-run-detail"
      data-run-id={run.id}
      data-status={run.status}
      className="min-w-0 space-y-4 rounded-lg border border-border/70 p-4 text-body [overflow-wrap:anywhere]"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="font-semibold">{a('runTitle')}</h3>
          {run.skill_version && (
            <p className="text-caption text-muted-foreground">
              {a('revision', { version: run.skill_version })}
            </p>
          )}
          {run.runner_model && (
            <p className="text-caption text-muted-foreground">
              {a('runner')} · {run.runner_model}
            </p>
          )}
          {stale && <p>{t('staleRun')}</p>}
        </div>
        <Badge variant="secondary">{t(`status.${run.status}`)}</Badge>
      </div>
      <div role="status">
        {run.max_trials != null && run.completed_trials != null && (
          <p className="font-medium tabular-nums">
            {a('progress', { total: run.max_trials, completed: run.completed_trials })}
          </p>
        )}
        {!!run.unmeasured_trials && <p>{a('unmeasured', { count: run.unmeasured_trials })}</p>}
      </div>
      <time
        data-testid="agent-run-updated-at"
        className="block text-caption tabular-nums text-muted-foreground"
        dateTime={run.updated_at}
      >
        {a('updatedAt', {
          time: formatDisplayDateTime(run.updated_at, {
            locale,
            format: { dateStyle: 'medium', timeStyle: 'medium' },
          }),
        })}
      </time>
      {cause && (
        <p
          role="alert"
          className="rounded-lg bg-status-danger-bg p-3 break-keep text-status-danger-text"
        >
          {cause}
        </p>
      )}
      {warnings.length > 0 && (
        <ul className="space-y-1 rounded-lg bg-status-danger-bg p-3 text-caption break-keep text-status-danger-text">
          {warnings.map((trial) => (
            <li key={trial.id}>
              {a('trial', {
                number: trial.case_index + 1,
                repeat: trial.repeat_index + 1,
                arm: a(trial.arm),
              })}{' '}
              ·{' '}
              {trial.reason_code
                ? failure(run, trial)
                : a(trial.passed === false ? 'trialStatus.failed' : 'trialStatus.unmeasured')}
            </li>
          ))}
        </ul>
      )}
      {query.isError && (
        <div role="alert">
          {a(denied ? 'accessLost' : 'readFailed')}
          {!denied && (
            <Button variant="link" className="min-h-11" onClick={() => void query.refetch()}>
              {a('reload')}
            </Button>
          )}
        </div>
      )}
      <div className="space-y-1">
        {typeof passed === 'number' && typeof failed === 'number' && (
          <p>{passed + failed > 0 ? a('passedCount', { passed, failed }) : a('noVerdict')}</p>
        )}
        {typeof rate === 'number' && (
          <p>{a('caseRate', { arm: a('with_skill'), rate: Math.round(rate * 1000) / 10 })}</p>
        )}
        {typeof baselineCounts?.passed_count === 'number' &&
          typeof baselineCounts.failed_count === 'number' &&
          baselineCounts.passed_count + baselineCounts.failed_count > 0 && (
            <p>
              {a('baselinePassed', {
                passed: baselineCounts.passed_count,
                failed: baselineCounts.failed_count,
              })}
            </p>
          )}
        {typeof baselineCounts?.pass_rate === 'number' && (
          <p>
            {a('caseRate', {
              arm: a('without_skill'),
              rate: Math.round(baselineCounts.pass_rate * 1000) / 10,
            })}
          </p>
        )}
        {!!negatives && <p className="text-caption">{a('negativeCount', { count: negatives })}</p>}
        {typeof valid === 'number' && typeof total === 'number' && total > valid && (
          <p>
            {valid === 0
              ? a('noPairs', { count: total })
              : a('validPairs', { total, count: valid })}
          </p>
        )}
        {typeof missing === 'number' && missing > 0 && (
          <p className="text-caption">{a('missingPairs', { count: missing })}</p>
        )}
        {typeof valid === 'number' && valid > 0 && (
          <>
            <SkillBenchmarkPanel run={run} />
            <p className="text-caption text-muted-foreground">{a('sampleSmall')}</p>
          </>
        )}
      </div>
      <TrialUsage run={run} />
      {!denied && (
        <>
          <div className="space-y-2">
            <h4 className="font-medium">{a('trialResults')}</h4>
            {trials.length > 0 && (
              <p className="text-caption text-muted-foreground">
                {a('trialResultsHint')} {a('timing')}
              </p>
            )}
            {canEdit && expired && trials.length > 0 && <p>{a('expired')}</p>}
            {query.isLoading && <p role="status">{a('loading')}</p>}
            {!query.isError && !query.isLoading && trials.length === 0 && <p>{a('noTrials')}</p>}
            <ol className="space-y-2">
              {trials.map((trial) => (
                <SkillAgentTrial
                  key={trial.id}
                  run={run}
                  trial={trial}
                  expired={expired}
                  canEdit={canEdit}
                />
              ))}
            </ol>
          </div>
          <AgentCaseResults run={run} cases={cases} canEdit={canEdit} />
        </>
      )}
    </section>
  )
}
