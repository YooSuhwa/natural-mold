'use client'
import { formatDisplayDateTime } from '@/lib/utils/display-format'

import { useState, useEffect } from 'react'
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
import { cn } from '@/lib/utils'
import { formatDisplayUsd } from '@/lib/utils/display-format'
import type { SkillEvaluationRunEstimate } from '@/lib/types/skill-evaluation'

type SkillEvaluationEstimateDialogProps = {
  readonly triggerOnly?: boolean
  readonly generating?: boolean
  readonly quoted?: boolean
  readonly failed?: boolean
  readonly open: boolean
  readonly setName: string
  readonly estimate: SkillEvaluationRunEstimate | null
  readonly isPending: boolean
  readonly isEstimating: boolean
  readonly baselineComparison: boolean
  readonly onBaselineComparisonChange: (next: boolean) => void
  readonly onOpenChange: (open: boolean) => void
  readonly onConfirm: () => void
}

const BASELINE_TOGGLE_ID = 'skill-evaluation-baseline-toggle'
const BASELINE_LABEL_ID = 'skill-evaluation-baseline-label'
const BASELINE_HINT_ID = 'skill-evaluation-baseline-hint'

function roundedSeconds(value: number): number {
  return Math.max(1, Math.ceil(value))
}

export function SkillEvaluationEstimateDialog({
  triggerOnly,
  generating,
  quoted,
  failed,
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
  const locale = useLocale()
  const t = useTranslations('skill.detailDialog.evaluation')

  const intro = useTranslations('skill.intake')
  const [paid, setPaid] = useState(false)
  const [external, setExternal] = useState(false)
  const [expired, setExpired] = useState(false)
  useEffect(() => {
    if (!estimate?.expires_at) return
    const timer = setTimeout(
      () => setExpired(true),
      Math.max(0, Date.parse(estimate.expires_at) - Date.now()),
    )
    return () => clearTimeout(timer)
  }, [estimate?.expires_at])
  return (
    <AlertDialog open={open} onOpenChange={onOpenChange}>
      <AlertDialogContent className="max-h-dvh overflow-auto">
        <AlertDialogHeader>
          <AlertDialogMedia>
            <Clock3 aria-hidden="true" />
          </AlertDialogMedia>
          <AlertDialogTitle>{generating ? intro('generate') : t('estimateTitle')}</AlertDialogTitle>
          <AlertDialogDescription>
            {generating ? intro('generateHelp') : t('estimateDescription', { name: setName })}
          </AlertDialogDescription>
        </AlertDialogHeader>
        {estimate ? (
          <div className="grid gap-2">
            <dl
              aria-busy={isEstimating}
              className={cn(
                'grid gap-2 rounded-lg border border-border/70 bg-muted/30 p-3 text-sm transition-opacity',
                isEstimating ? 'opacity-60' : null,
              )}
            >
              <div className="flex items-center justify-between gap-3">
                <dt className="text-muted-foreground">{t('estimateCaseCount')}</dt>
                <dd className="font-medium">{estimate.case_count}</dd>
              </div>
              <div className="flex items-center justify-between gap-3">
                <dt className="text-muted-foreground">{t('estimateModelCalls')}</dt>
                <dd className="font-medium">{estimate.model_call_count}</dd>
              </div>
              <div className="flex items-center justify-between gap-3">
                <dt className="text-muted-foreground">{t('estimateDuration')}</dt>
                <dd className="font-medium">
                  {t('estimateSeconds', { count: roundedSeconds(estimate.estimated_seconds) })}
                </dd>
              </div>
              <div className="flex items-center justify-between gap-3">
                <dt className="text-muted-foreground">{t('estimateTimeout')}</dt>
                <dd className="font-medium">
                  {t('estimateSeconds', { count: roundedSeconds(estimate.timeout_seconds) })}
                </dd>
              </div>
              {estimate.call_timeout_seconds != null && (
                <div className="flex items-center justify-between gap-3">
                  <dt className="text-muted-foreground">{t('estimateCallTimeout')}</dt>
                  <dd className="font-medium">
                    {t('estimateSeconds', { count: estimate.call_timeout_seconds })}
                  </dd>
                </div>
              )}
              <div className="flex items-center justify-between gap-3">
                <dt className="text-muted-foreground">{t('estimateCost')}</dt>
                <dd className="font-medium" data-testid="estimate-cost">
                  {estimate.pricing_available
                    ? formatDisplayUsd(estimate.estimated_cost_usd)
                    : t('estimateCostUnpriced')}
                </dd>
              </div>
              {estimate.pricing_available && estimate.runner_model ? (
                <div className="flex items-center justify-between gap-3">
                  <dt className="text-muted-foreground">{t('estimateRunnerModel')}</dt>
                  <dd className="max-w-48 truncate font-mono text-xs" title={estimate.runner_model}>
                    {estimate.runner_model}
                  </dd>
                </div>
              ) : null}
            </dl>
            {!generating && !triggerOnly && (
              <label
                htmlFor={BASELINE_TOGGLE_ID}
                className="flex items-center justify-between gap-3 rounded-lg border border-border/70 bg-muted/30 p-3 text-sm"
              >
                <span className="flex flex-col gap-0.5">
                  <span id={BASELINE_LABEL_ID} className="font-medium">
                    {t('estimateBaseline')}
                  </span>
                  <span id={BASELINE_HINT_ID} className="text-xs text-muted-foreground">
                    {t('estimateBaselineHint')}
                  </span>
                </span>
                <Checkbox
                  id={BASELINE_TOGGLE_ID}
                  checked={baselineComparison}
                  onCheckedChange={(next) => onBaselineComparisonChange(Boolean(next))}
                  disabled={isPending || isEstimating}
                  aria-labelledby={BASELINE_LABEL_ID}
                  aria-describedby={BASELINE_HINT_ID}
                  data-testid="estimate-baseline-toggle"
                />
              </label>
            )}
            {quoted && (
              <div className="grid gap-2 text-body [overflow-wrap:anywhere]">
                <p>{intro('revision', { id: estimate.revision_id ?? '—' })}</p>
                <p>
                  {intro('maximum', { count: estimate.max_model_calls ?? 0 })} ·{' '}
                  {intro('expires', {
                    date: estimate.expires_at
                      ? formatDisplayDateTime(estimate.expires_at, { locale })
                      : '—',
                  })}
                </p>
                <label className="flex min-h-11 items-center gap-2">
                  <Checkbox checked={paid} onCheckedChange={(v) => setPaid(Boolean(v))} />
                  {intro('paid', { cost: estimate.maximum_usd ?? '—' })}
                </label>
                <label className="flex min-h-11 items-center gap-2">
                  <Checkbox checked={external} onCheckedChange={(v) => setExternal(Boolean(v))} />
                  {intro(
                    generating
                      ? 'generationExternal'
                      : triggerOnly
                        ? 'triggerExternal'
                        : 'external',
                    {
                      provider:
                        estimate.provider === 'openai'
                          ? 'OpenAI'
                          : estimate.provider === 'anthropic'
                            ? 'Anthropic'
                            : (estimate.provider ?? '—'),
                    },
                  )}
                </label>
                {(expired || failed) && <p role="alert">{intro('quoteError')}</p>}
              </div>
            )}
          </div>
        ) : null}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={isPending}>{t('estimateCancel')}</AlertDialogCancel>
          <AlertDialogAction
            onClick={onConfirm}
            disabled={
              isPending ||
              isEstimating ||
              Boolean(quoted && (!external || !paid || expired || failed || !estimate?.quote_id))
            }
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
