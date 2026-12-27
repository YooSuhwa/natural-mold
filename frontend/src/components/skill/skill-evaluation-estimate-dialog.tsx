'use client'

import { useId, useRef, useState, type ReactNode, type RefObject } from 'react'
import { Clock3 } from 'lucide-react'
import { useLocale, useTranslations } from 'next-intl'

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogMedia,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Checkbox } from '@/components/ui/checkbox'
import { formatDisplayDateTime, formatDisplayUsd } from '@/lib/utils/display-format'
import { parseTimestamp } from '@/lib/utils/format-relative-time'
import type {
  AgentEvaluationOptions,
  SkillEvaluationRunEstimate,
} from '@/lib/types/skill-evaluation'

import { useEvaluationAlertFocus } from './use-evaluation-alert-focus'
import { useEvaluationDeadline } from './use-evaluation-deadline'

export type EvaluationConsent = {
  readonly paid_consent: true
  readonly external_consent: true
  readonly command_consent?: true
}

type SkillEvaluationEstimateDialogProps = {
  readonly opener?: RefObject<HTMLButtonElement | null>
  readonly triggerOnly?: boolean
  readonly generating?: boolean
  readonly quoted?: boolean
  readonly agentOptions?: AgentEvaluationOptions
  readonly hasPositive?: boolean
  readonly error?: string | null
  readonly open: boolean
  readonly setName: string
  readonly estimate: SkillEvaluationRunEstimate
  readonly isPending: boolean
  readonly isEstimating: boolean
  readonly baselineComparison: boolean
  readonly onBaselineComparisonChange: (next: boolean) => void
  readonly onOpenChange: (open: boolean) => void
  readonly onConfirm: (consent?: EvaluationConsent) => void
}

function Item({ label, children }: { readonly label: string; readonly children: ReactNode }) {
  return (
    <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 max-w-full font-medium">{children}</dd>
    </div>
  )
}

function providerLabel(provider?: string | null) {
  if (provider === 'openai') return 'OpenAI'
  if (provider === 'anthropic') return 'Anthropic'
  return provider ?? '—'
}

function formatEstimateUsd(amount: number) {
  return formatDisplayUsd(amount, { maximumFractionDigits: 8 })
}

function QuoteDetails({
  estimate,
  options,
  quoted,
}: {
  readonly estimate: SkillEvaluationRunEstimate
  readonly options?: AgentEvaluationOptions
  readonly quoted?: boolean
}) {
  const locale = useLocale()
  const t = useTranslations('skill.detailDialog.evaluation')
  const a = useTranslations('skill.detailDialog.evaluation.agent')
  const intro = useTranslations('skill.intake')
  const runner = estimate.slot_models?.agent ?? {
    provider: estimate.provider,
    model_name: estimate.runner_model,
  }
  const grader = estimate.slot_models ? estimate.slot_models.grade : runner
  const maximum = quoted ? estimate.maximum_usd : null
  const estimated = estimate.pricing_available
    ? formatEstimateUsd(estimate.estimated_cost_usd)
    : null
  const showEstimate =
    !maximum || (!options && estimated !== null && estimated !== formatEstimateUsd(Number(maximum)))
  return (
    <dl className="grid min-w-0 gap-2 rounded-lg border bg-muted/30 p-3 text-body">
      {options ? (
        <>
          <Item label={a('choices')}>
            {options.case_indexes.map((index) => a('case', { number: index + 1 })).join(', ')}
          </Item>
          <Item label={a('trialCount')}>
            {a('repeats', { count: options.repeats })} ·{' '}
            {a('trials', { count: estimate.max_trials ?? '—' })}
          </Item>
          <Item label={a('runner')}>
            {providerLabel(runner.provider)} · {runner.model_name}
          </Item>
          <Item label={a('grader')}>
            {grader ? providerLabel(grader.provider) + ' · ' + grader.model_name : a('noGrader')}
          </Item>
        </>
      ) : (
        <>
          <Item label={t('estimateCaseCount')}>{estimate.case_count}</Item>
          {estimate.pricing_available && estimate.runner_model && (
            <Item label={t('estimateRunnerModel')}>{estimate.runner_model}</Item>
          )}
        </>
      )}
      <Item label={t('estimateModelCalls')}>
        {estimate.model_call_count}
        {estimate.max_model_calls != null &&
          ' · ' + intro('maximum', { count: estimate.max_model_calls })}
      </Item>
      <Item label={t('estimateDuration')}>
        {t('estimateSeconds', { count: Math.ceil(estimate.estimated_seconds) })}
      </Item>
      <Item label={t('estimateTimeout')}>
        {t('estimateSeconds', { count: Math.ceil(estimate.timeout_seconds) })}
      </Item>
      {options && estimate.max_steps != null && estimate.trial_timeout_seconds != null && (
        <div>
          <dt className="sr-only">{a('trialLimitsLabel')}</dt>
          <dd>
            {a('trialLimits', {
              steps: estimate.max_steps,
              seconds: estimate.trial_timeout_seconds,
            })}
          </dd>
        </div>
      )}
      {estimate.call_timeout_seconds != null && (
        <Item label={t('estimateCallTimeout')}>
          {t('estimateSeconds', { count: estimate.call_timeout_seconds })}
        </Item>
      )}
      {showEstimate && (
        <Item label={t('estimateCost')}>
          <span data-testid="estimate-cost">{estimated ?? t('estimateCostUnpriced')}</span>
        </Item>
      )}
      {maximum && (
        <Item label={a('maxCost')}>
          <span data-testid={showEstimate ? undefined : 'estimate-cost'}>{'$' + maximum}</span>
        </Item>
      )}
      {quoted && (
        <div className="grid gap-1 border-t pt-2 text-caption">
          <dt>{intro('revision', { id: estimate.revision_id ?? '—' })}</dt>
          <dd>
            {intro('expires', {
              date: estimate.expires_at
                ? formatDisplayDateTime(estimate.expires_at, { locale })
                : '—',
            })}
          </dd>
        </div>
      )}
    </dl>
  )
}

export function SkillEvaluationEstimateDialog({
  opener,
  triggerOnly,
  generating,
  quoted,
  agentOptions,
  hasPositive,
  error,
  open,
  setName,
  estimate,
  isPending,
  isEstimating,
  baselineComparison,
  onBaselineComparisonChange,
  onOpenChange,
  onConfirm,
}: SkillEvaluationEstimateDialogProps) {
  const t = useTranslations('skill.detailDialog.evaluation')
  const intro = useTranslations('skill.intake')
  const a = useTranslations('skill.detailDialog.evaluation.agent')
  const [paid, setPaid] = useState(false)
  const [external, setExternal] = useState(false)
  const [command, setCommand] = useState(false)
  const expired = useEvaluationDeadline(estimate.expires_at)
  const toggle = useId()
  const heading = useRef<HTMLHeadingElement>(null)
  const dismissed = useRef(false)
  const consentStatus = useId()
  const alertId = useId()
  const isAgent = !!agentOptions
  const noGrade = !!estimate.slot_models && !estimate.slot_models.grade
  const missingQuote =
    quoted && (!estimate.quote_id || !estimate.expires_at || !estimate.maximum_usd)
  const problem = expired
    ? a('failures.quote_expired')
    : error || (missingQuote ? intro('quoteError') : null)
  const blocked = !!error || isPending || isEstimating || expired || !!missingQuote
  const canConfirm = !blocked && (!quoted || (paid && external && (!isAgent || command)))

  const alert = useEvaluationAlertFocus(open ? problem : null)

  function confirm() {
    if (!canConfirm) return
    if (!quoted) return onConfirm()
    if (!estimate.expires_at || parseTimestamp(estimate.expires_at).getTime() <= Date.now()) return
    if (paid && external) {
      onConfirm({
        paid_consent: paid,
        external_consent: external,
        ...(isAgent && command ? { command_consent: command } : {}),
      })
    }
  }

  return (
    <AlertDialog
      open={open}
      onOpenChange={(next) => {
        if (isPending) return
        dismissed.current = !next
        onOpenChange(next)
      }}
    >
      <AlertDialogContent
        initialFocus={problem ? alert : isAgent ? heading : undefined}
        finalFocus={
          opener
            ? () => {
                const button = opener.current
                return dismissed.current && button?.isConnected && !button.disabled ? button : false
              }
            : undefined
        }
        className="max-h-dvh min-w-0 overflow-y-auto [overflow-wrap:anywhere] data-[size=default]:sm:max-w-xl"
      >
        <AlertDialogHeader>
          <AlertDialogMedia>
            <Clock3 aria-hidden="true" />
          </AlertDialogMedia>
          <AlertDialogTitle
            ref={heading}
            tabIndex={isAgent ? -1 : undefined}
            className="rounded-sm focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-hidden"
          >
            {isAgent ? a('reviewTitle') : generating ? intro('generate') : t('estimateTitle')}
          </AlertDialogTitle>
          <AlertDialogDescription>
            {isAgent
              ? a('reviewDescription', { name: setName })
              : generating
                ? intro('generateHelp')
                : t('estimateDescription', { name: setName })}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <div className="grid min-w-0 gap-3 text-body" aria-busy={isEstimating}>
          {isEstimating ? (
            <p role="status">{t('estimatePending')}</p>
          ) : (
            <QuoteDetails estimate={estimate} options={agentOptions} quoted={quoted} />
          )}
          {!generating && !triggerOnly && (!isAgent || hasPositive) && (
            <label
              htmlFor={toggle}
              className="flex min-h-11 items-center justify-between gap-3 rounded-lg border p-3"
            >
              <span className="min-w-0">
                <span id={toggle + '-label'} className="block font-medium">
                  {isAgent ? a('compare') : t('estimateBaseline')}
                </span>
                <span id={toggle + '-hint'} className="block text-caption text-muted-foreground">
                  {isAgent ? a('compareHint') : t('estimateBaselineHint')}
                </span>
              </span>
              <Checkbox
                id={toggle}
                checked={baselineComparison}
                onCheckedChange={(next) => onBaselineComparisonChange(next === true)}
                disabled={isPending || isEstimating || expired}
                aria-labelledby={toggle + '-label'}
                aria-describedby={toggle + '-hint'}
                data-testid="estimate-baseline-toggle"
              />
            </label>
          )}
          {quoted && !isEstimating && !error && !expired && !missingQuote && (
            <fieldset disabled={isPending} className="grid min-w-0 gap-2">
              <legend className="mb-1 font-medium">{a('consentLabel')}</legend>
              <label className="flex min-h-11 items-start gap-2">
                <Checkbox
                  data-testid="consent-paid"
                  className="mt-1"
                  checked={paid}
                  onCheckedChange={(v) => setPaid(v === true)}
                />
                <span>
                  {isAgent
                    ? a('paid', { cost: estimate.maximum_usd ?? '—' })
                    : intro('paid', { cost: estimate.maximum_usd ?? '—' })}
                </span>
              </label>
              <label className="flex min-h-11 items-start gap-2">
                <Checkbox
                  data-testid="consent-external"
                  className="mt-1"
                  checked={external}
                  onCheckedChange={(v) => setExternal(v === true)}
                />
                <span>
                  {isAgent
                    ? a(noGrade ? 'externalWithoutGrading' : 'external')
                    : intro(
                        generating
                          ? 'generationExternal'
                          : triggerOnly
                            ? 'triggerExternal'
                            : 'external',
                        { provider: providerLabel(estimate.provider) },
                      )}
                </span>
              </label>
              {isAgent && (
                <>
                  <label className="flex min-h-11 items-start gap-2">
                    <Checkbox
                      data-testid="consent-command"
                      className="mt-1"
                      checked={command}
                      onCheckedChange={(v) => setCommand(v === true)}
                    />
                    <span>{a('command')}</span>
                  </label>
                  <p
                    id={consentStatus}
                    role="status"
                    className="text-caption text-muted-foreground"
                  >
                    {a('consentCount', {
                      count: Number(paid) + Number(external) + Number(command),
                    })}
                  </p>
                  <p className="text-caption text-muted-foreground">{a('budgetHint')}</p>
                </>
              )}
            </fieldset>
          )}
          {problem && (
            <p
              ref={alert}
              id={alertId}
              tabIndex={-1}
              role="alert"
              className="rounded-sm text-status-danger-text focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-hidden"
            >
              {problem}
            </p>
          )}
        </div>
        <AlertDialogFooter>
          <AlertDialogCancel className="min-h-11" disabled={isPending}>
            {t('estimateCancel')}
          </AlertDialogCancel>
          <AlertDialogAction
            className="min-h-11 transition-colors"
            onClick={confirm}
            aria-describedby={problem ? alertId : isAgent && !blocked ? consentStatus : undefined}
            disabled={!canConfirm}
          >
            {isPending
              ? t('runAgainPending')
              : generating
                ? intro('generateConfirm')
                : t('estimateConfirm')}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
