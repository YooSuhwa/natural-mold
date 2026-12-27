'use client'

import { useLayoutEffect, useRef, useState } from 'react'
import { CircleStop, KeyRound, RefreshCw } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { cn } from '@/lib/utils'
import {
  isActiveEvaluation,
  useCancelSkillEvaluationRun,
  useCreateSkillEvaluationRun,
  useEstimateSkillEvaluationRun,
  useSkillAgentAvailability,
} from '@/lib/hooks/use-skill-evaluations'
import type {
  AgentEvaluationOptions,
  AnswerEvaluationOptions,
  EvaluationOptions,
  SkillEvaluationKind,
  SkillEvaluationModelRole,
  SkillEvaluationRun,
  SkillEvaluationRunEstimate,
  SkillEvaluationSet,
  SkillLatestEvaluationSummary,
} from '@/lib/types/skill-evaluation'
import { draftCase } from '@/lib/skill-case-draft'
import {
  SkillEvaluationEstimateDialog,
  type EvaluationConsent,
} from './skill-evaluation-estimate-dialog'
import { useEvaluationMessage } from './skill-evaluation-messages'
import {
  AgentCaseChoices,
  EvaluationMethod,
  EvaluationModelSelect,
  RepeatSelect,
} from './skill-evaluation-options'
import { SkillEvaluationSummaryBadge } from './skill-evaluation-summary-badge'

type SkillEvaluationSetCardProps = {
  readonly evaluationMode?: 'quoted' | 'disabled'
  readonly canEdit?: boolean
  readonly currentSkillContentHash?: string | null
  readonly needsCredentialSetup: boolean
  readonly onOpenCredentials: () => void
  readonly onSelect: (kind: SkillEvaluationKind, runId?: string) => void
  readonly onEdit: () => void
  readonly editing: boolean
  readonly kind: SkillEvaluationKind
  readonly selected: boolean
  readonly selectedRun?: SkillEvaluationRun | null
  readonly set: SkillEvaluationSet
  readonly skillId: string
}

type Estimate = {
  readonly data: SkillEvaluationRunEstimate
  readonly options: EvaluationOptions | boolean
  readonly requestId: number
  readonly pending?: boolean
}

function latestSummary(
  set: SkillEvaluationSet,
  hash?: string | null,
): SkillLatestEvaluationSummary {
  const run = set.latest_run
  if (!run) return { status: 'missing' }
  const stale = hash && run.skill_content_hash && run.skill_content_hash !== hash
  return {
    status: stale && run.status === 'completed' ? 'stale' : run.status,
    latest_run_id: run.id,
    evaluation_set_id: set.id,
    pass_rate: typeof run.summary?.pass_rate === 'number' ? run.summary.pass_rate : null,
    skill_content_hash: run.skill_content_hash ?? null,
    created_at: run.created_at,
    completed_at: run.completed_at ?? null,
  }
}

function matchesAgentEstimate(
  estimate: SkillEvaluationRunEstimate,
  request: AgentEvaluationOptions,
  set: SkillEvaluationSet,
) {
  const model = estimate.slot_models?.agent
  const grader = estimate.slot_models?.grade
  const positives = request.case_indexes
    .map((index) => draftCase(set.evals[index]))
    .filter((row) => !row.negative)
  const graded = positives.some(
    ({ expected }) =>
      expected.text.trim() && !(expected.structured && ['{}', '[]'].includes(expected.text)),
  )
  const trials =
    (request.case_indexes.length + (request.baseline_comparison ? positives.length : 0)) *
    request.repeats
  return (
    estimate.kind === 'agent' &&
    estimate.requires_command_consent === true &&
    estimate.pricing_available === true &&
    !!estimate.revision_id &&
    estimate.uses_baseline_comparison === request.baseline_comparison &&
    estimate.case_count === request.case_indexes.length &&
    estimate.max_trials === trials &&
    /^(0|[1-9][0-9]{0,11})\.[0-9]{8}$/.test(estimate.maximum_usd ?? '') &&
    !!estimate.provider &&
    !!estimate.runner_model &&
    estimate.case_indexes?.length === request.case_indexes.length &&
    estimate.case_indexes.every((index, i) => index === request.case_indexes[i]) &&
    !!model &&
    model.provider === estimate.provider &&
    model.model_name === estimate.runner_model &&
    (graded ? !!grader?.provider && !!grader.model_name : !grader)
  )
}

export function SkillEvaluationSetCard({
  evaluationMode,
  canEdit,
  currentSkillContentHash,
  needsCredentialSetup,
  onOpenCredentials,
  onSelect,
  onEdit,
  editing,
  selected,
  selectedRun,
  set,
  skillId,
  kind,
}: SkillEvaluationSetCardProps) {
  const t = useTranslations('skill.detailDialog.evaluation')
  const a = useTranslations('skill.detailDialog.evaluation.agent')
  const intro = useTranslations('skill.intake')
  const message = useEvaluationMessage()
  const [answer, setAnswer] = useState<AnswerEvaluationOptions>({
    version: 2,
    baseline_comparison: true,
    repeats: 1,
    trigger_only: false,
    trigger_enabled: false,
    grader_model_id: 'text_primary',
  })
  const [agent, setAgent] = useState<AgentEvaluationOptions>(() => ({
    version: 2,
    kind: 'agent',
    case_indexes: set.evals.slice(0, 3).map((_, index) => index),
    baseline_comparison: true,
    repeats: 1,
    grader_model_id: 'text_primary',
  }))
  const [runner, setRunner] = useState<SkillEvaluationModelRole>('text_primary')
  const [estimate, setEstimate] = useState<Estimate | null>(null)
  const [failure, setFailure] = useState<Error | 'quote_changed' | null>(null)
  const error = failure ? message(failure, 'quote_error') : null
  const requestId = useRef(0)
  const estimateButton = useRef<HTMLButtonElement>(null)
  const generateButton = useRef<HTMLButtonElement>(null)
  const quoted = evaluationMode === 'quoted' && canEdit === true
  const legacy = evaluationMode === undefined
  const isAgent = kind === 'agent'
  const active = isAgent ? set.latest_agent_run : set.latest_run
  const current = selected ? selectedRun : active
  const target = current && isActiveEvaluation(current) ? current : null
  const runAgain = useCreateSkillEvaluationRun(skillId, set.id)
  const estimateRun = useEstimateSkillEvaluationRun(skillId, set.id, selected)
  const cancelRun = useCancelSkillEvaluationRun(skillId, set.id)
  const availability = useSkillAgentAvailability(
    quoted ? skillId : null,
    currentSkillContentHash,
    agent.grader_model_id,
    runner,
  )
  const available = quoted && !availability.isError && availability.data?.available === true
  const agentAllowed = isAgent && available
  useLayoutEffect(() => {
    requestId.current += 1
  }, [kind, agentAllowed])
  useLayoutEffect(() => {
    if (!selected) requestId.current += 1
  }, [selected])
  const hasPositive = agent.case_indexes.some((index) => !draftCase(set.evals[index]).negative)
  const agentOptions: AgentEvaluationOptions = {
    ...agent,
    baseline_comparison: hasPositive && agent.baseline_comparison,
    ...(runner !== agent.grader_model_id ? { runner_model_id: runner } : {}),
  }
  const busy = runAgain.isPending || cancelRun.isPending
  const canRequest =
    !busy &&
    !editing &&
    !estimateRun.isPending &&
    !isActiveEvaluation(active) &&
    (isAgent
      ? available && agent.case_indexes.length > 0 && agent.case_indexes.length <= 5
      : quoted || legacy)
  const options = estimate?.options
  const reviewed = typeof options === 'object' ? options : null
  if (!selected && (estimate || failure)) {
    setEstimate(null)
    setFailure(null)
  } else if (reviewed?.kind === 'agent' && !agentAllowed && !runAgain.isPending) {
    setEstimate(null)
    setFailure('quote_changed')
  }
  const proposal = reviewed?.kind !== 'agent' && reviewed?.generate_cases
  const availabilityMessage = !quoted
    ? a(canEdit ? 'failures.evaluation_disabled' : 'failures.permission_required')
    : message(availability.data?.reason_code, 'unavailable')

  function resetEstimate() {
    requestId.current += 1
    setEstimate(null)
    setFailure(null)
  }

  function requestEstimate(next: EvaluationOptions | boolean) {
    if (!selected) onSelect(kind)
    const id = ++requestId.current
    setFailure(null)
    setEstimate((previous) => previous && { ...previous, requestId: id, pending: true })
    estimateRun.mutate(next, {
      onSuccess: (data) => {
        if (requestId.current !== id) return
        const match =
          typeof next === 'object' && next.kind === 'agent'
            ? matchesAgentEstimate(data, next, set)
            : data.kind !== 'agent'
        if (!match) {
          setEstimate(null)
          setFailure('quote_changed')
          return
        }
        setEstimate({ data, options: next, requestId: id })
      },
      onError: (failure) => {
        if (requestId.current !== id) return
        setEstimate(null)
        setFailure(failure)
      },
    })
  }

  function updateAnswer(patch: Partial<AnswerEvaluationOptions>) {
    resetEstimate()
    setAnswer({ ...answer, ...patch })
  }

  function updateAgent(patch: Partial<AgentEvaluationOptions>) {
    resetEstimate()
    setAgent({ ...agent, ...patch })
  }

  function changeBaseline(next: boolean) {
    if (typeof options === 'boolean') requestEstimate(next)
    else if (options) {
      if (options.kind === 'agent') setAgent({ ...agent, baseline_comparison: next })
      requestEstimate({ ...options, baseline_comparison: next })
    }
  }

  function confirm(consent?: EvaluationConsent) {
    if (
      !estimate ||
      estimate.requestId !== requestId.current ||
      estimate.pending ||
      !canRequest ||
      error
    )
      return
    const { quote_id, expires_at, maximum_usd } = estimate.data
    const request = estimate.options
    const onSuccess = (run: SkillEvaluationRun) => {
      resetEstimate()
      onSelect(run.kind ?? 'answer', run.id)
    }
    const onError = (error: Error) => {
      setFailure(error)
    }
    if (typeof request === 'boolean') {
      if (legacy) runAgain.mutate(request, { onSuccess, onError })
      return
    }
    if (
      !consent?.external_consent ||
      !consent.paid_consent ||
      !quote_id ||
      !expires_at ||
      !maximum_usd
    )
      return
    const quote = {
      quote_id,
      expires_at,
      budget_usd: maximum_usd,
      paid_consent: consent.paid_consent,
      external_consent: consent.external_consent,
    } as const
    if (request.kind === 'agent') {
      if (!isAgent || !consent.command_consent) return
      runAgain.mutate(
        { ...request, ...quote, command_consent: consent.command_consent },
        { onSuccess, onError },
      )
    } else if (!isAgent) {
      runAgain.mutate({ ...request, ...quote }, { onSuccess, onError })
    }
  }

  return (
    <article
      data-testid={`evaluation-set-${set.id}`}
      className={cn(
        'min-w-0 space-y-3 rounded-lg border border-border/70 p-3 text-body [overflow-wrap:anywhere]',
        selected && 'border-primary-strong/60 bg-primary-strong/5',
      )}
    >
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-2">
        <Button
          type="button"
          variant="ghost"
          className="h-auto min-h-11 min-w-0 max-w-full justify-start px-1 text-left whitespace-normal"
          aria-label={t('selectSet', { name: set.name })}
          aria-pressed={selected}
          onClick={() => onSelect(kind)}
        >
          <span className="min-w-0 font-semibold">{set.name}</span>
        </Button>
        {canEdit && (
          <Button
            variant="outline"
            className="min-h-11"
            disabled={editing || busy}
            onClick={onEdit}
          >
            {intro('edit')}
          </Button>
        )}
      </div>
      {set.description && (
        <p className="line-clamp-2 text-caption text-muted-foreground">{set.description}</p>
      )}
      <div className="flex min-w-0 flex-wrap items-center gap-2 text-caption text-muted-foreground">
        <span>{t('caseCount', { count: set.evals.length })}</span>
        {!legacy && <span>{a('answer')}</span>}
        <SkillEvaluationSummaryBadge summary={latestSummary(set, currentSkillContentHash)} />
        {set.latest_agent_run && (
          <span>
            {a('run')} · {t(`status.${set.latest_agent_run.status}`)}
          </span>
        )}
      </div>
      {!legacy && (
        <EvaluationMethod
          kind={kind}
          disabled={busy || editing}
          onSelect={(next) => {
            resetEstimate()
            onSelect(next)
          }}
          recommended={available}
          checking={quoted && availability.isFetching}
          reason={availabilityMessage}
          retry={
            quoted && !available && availability.isFetched
              ? () => void availability.refetch()
              : undefined
          }
        />
      )}
      {quoted && !target && (
        <fieldset disabled={busy || editing} className="grid min-w-0 gap-3">
          {(set.latest_run || set.latest_agent_run || selectedRun) && (
            <legend className="mb-2 font-semibold">{a('nextSettings')}</legend>
          )}
          {isAgent ? (
            <>
              <AgentCaseChoices
                set={set}
                indexes={agent.case_indexes}
                onChange={(case_indexes) => updateAgent({ case_indexes })}
              />
              <div className="grid min-w-0 gap-2 sm:grid-cols-3">
                <RepeatSelect
                  agent
                  value={agent.repeats}
                  onChange={(repeats) => updateAgent({ repeats })}
                />
                <EvaluationModelSelect
                  label={a('runner')}
                  value={runner}
                  testId="agent-runner-model"
                  onChange={(next) => {
                    resetEstimate()
                    setRunner(next)
                  }}
                />
                <EvaluationModelSelect
                  label={a('grader')}
                  value={agent.grader_model_id}
                  testId="agent-grader-model"
                  onChange={(grader_model_id) => updateAgent({ grader_model_id })}
                />
              </div>
              {hasPositive ? (
                <label className="flex min-h-11 items-center gap-2">
                  <Checkbox
                    checked={agent.baseline_comparison}
                    onCheckedChange={(v) => updateAgent({ baseline_comparison: v === true })}
                  />
                  {a('compare')}
                </label>
              ) : (
                <p className="text-caption text-muted-foreground">
                  {a(agent.case_indexes.length ? 'noPositive' : 'caseSelectPrompt')}
                </p>
              )}
            </>
          ) : (
            <>
              <div className="grid min-w-0 gap-2 sm:grid-cols-2">
                <RepeatSelect
                  agent={false}
                  value={answer.repeats}
                  disabled={answer.trigger_only}
                  onChange={(repeats) => updateAnswer({ repeats })}
                />
                <EvaluationModelSelect
                  label={intro('model')}
                  value={answer.grader_model_id}
                  onChange={(grader_model_id) => updateAnswer({ grader_model_id })}
                />
              </div>
              <label className="flex min-h-11 items-center gap-2">
                <Checkbox
                  checked={answer.trigger_enabled}
                  disabled={answer.trigger_only}
                  onCheckedChange={(v) => updateAnswer({ trigger_enabled: v === true })}
                />
                {intro('trigger')}
              </label>
              <label className="flex min-h-11 items-center gap-2">
                <Checkbox
                  checked={answer.trigger_only}
                  onCheckedChange={(v) =>
                    updateAnswer({
                      trigger_only: v === true,
                      trigger_enabled: true,
                      repeats: 1,
                      baseline_comparison: v !== true,
                    })
                  }
                />
                {intro('triggerOnly')}
              </label>
              <Button
                ref={generateButton}
                variant="outline"
                className="h-auto min-h-11 whitespace-normal"
                disabled={!canRequest}
                onClick={() =>
                  requestEstimate({
                    ...answer,
                    generate_cases: true,
                    trigger_only: false,
                    repeats: 1,
                    trigger_enabled: false,
                    baseline_comparison: false,
                  })
                }
              >
                {intro('generate')}
              </Button>
            </>
          )}
        </fieldset>
      )}
      {editing && <p className="text-caption text-muted-foreground">{a('editBlocked')}</p>}
      <div className="flex flex-wrap justify-end gap-2">
        {target && (canEdit || legacy) ? (
          <Button
            type="button"
            variant="outline"
            className="min-h-11"
            disabled={busy}
            data-testid={`cancel-run-${target.id}`}
            aria-label={t('cancelRunFor', { name: set.name })}
            onClick={() => {
              onSelect(kind, target.id)
              cancelRun.mutate({ runId: target.id, data: { reason: 'user_requested' } })
            }}
          >
            <CircleStop aria-hidden="true" />
            {cancelRun.isPending ? t('cancelPending') : t('cancelRun')}
          </Button>
        ) : isActiveEvaluation(active) && active ? (
          <Button
            type="button"
            variant="outline"
            className="min-h-11"
            onClick={() => onSelect(kind, active.id)}
          >
            {a('latest')}
          </Button>
        ) : !isAgent && needsCredentialSetup && (legacy || canEdit) ? (
          <Button
            type="button"
            variant="outline"
            className="min-h-11"
            aria-label={t('connectCredentialsFor', { name: set.name })}
            onClick={onOpenCredentials}
          >
            <KeyRound aria-hidden="true" />
            {t('connectCredentials')}
          </Button>
        ) : (
          <Button
            type="button"
            variant="outline"
            className="min-h-11"
            disabled={!canRequest}
            aria-label={
              isAgent ? a('estimateFor', { name: set.name }) : t('runAgainFor', { name: set.name })
            }
            ref={estimateButton}
            data-testid={isAgent ? 'agent-estimate' : 'answer-estimate'}
            onClick={() => requestEstimate(isAgent ? agentOptions : quoted ? answer : true)}
          >
            <RefreshCw aria-hidden="true" />
            {estimateRun.isPending ? t('estimatePending') : isAgent ? a('estimate') : t('runAgain')}
          </Button>
        )}
      </div>
      {cancelRun.isError && <p role="alert">{message(cancelRun.error)}</p>}
      {error && !estimate && <p role="alert">{error}</p>}
      {estimate && (
        <SkillEvaluationEstimateDialog
          key={estimate.requestId}
          opener={proposal ? generateButton : estimateButton}
          generating={proposal}
          triggerOnly={reviewed?.kind !== 'agent' && reviewed?.trigger_only && !proposal}
          quoted={quoted}
          agentOptions={reviewed?.kind === 'agent' ? reviewed : undefined}
          hasPositive={hasPositive}
          error={error ?? (isAgent && !available ? availabilityMessage : null)}
          open
          setName={set.name}
          estimate={estimate.data}
          isPending={runAgain.isPending}
          isEstimating={!!estimate.pending || estimateRun.isPending}
          baselineComparison={
            typeof options === 'boolean' ? options : !!reviewed?.baseline_comparison
          }
          onBaselineComparisonChange={changeBaseline}
          onOpenChange={(open) => {
            if (!open) resetEstimate()
          }}
          onConfirm={confirm}
        />
      )}
    </article>
  )
}
