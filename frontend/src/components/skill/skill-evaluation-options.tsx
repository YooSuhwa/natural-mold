'use client'

import { useId } from 'react'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { cn } from '@/lib/utils'
import type {
  SkillEvaluationKind,
  SkillEvaluationModelRole,
  SkillEvaluationSet,
} from '@/lib/types/skill-evaluation'
import { draftCase } from '@/lib/skill-case-draft'

export function EvaluationMethod({
  kind,
  onSelect,
  disabled,
  reason,
  recommended,
  checking,
  retry,
}: {
  readonly kind: SkillEvaluationKind
  readonly onSelect: (kind: SkillEvaluationKind) => void
  readonly disabled: boolean
  readonly reason?: string | null
  readonly recommended: boolean
  readonly checking: boolean
  readonly retry?: () => void
}) {
  const t = useTranslations('skill.detailDialog.evaluation.agent')
  const group = useId()
  return (
    <fieldset className="grid min-w-0 gap-2" disabled={disabled}>
      <legend className="mb-2 font-medium">{t('choose')}</legend>
      <div className="grid gap-2 sm:grid-cols-2">
        {(['answer', 'agent'] as const).map((method) => {
          const agent = method === 'agent'
          return (
            <label
              key={method}
              className={cn(
                'flex min-h-11 min-w-0 cursor-pointer items-start gap-2 rounded-lg border p-3 focus-within:ring-2 focus-within:ring-ring',
                method === kind ? 'border-primary-strong bg-muted/50' : 'border-border',
              )}
            >
              <input
                type="radio"
                name={group}
                value={method}
                checked={method === kind}
                aria-labelledby={group + method}
                aria-describedby={
                  group + method + '-hint' + (agent ? ' ' + group + '-availability' : '')
                }
                onChange={() => onSelect(method)}
                className="mt-1"
              />
              <span className="min-w-0">
                <span className="block font-medium" id={group + method}>
                  {t(agent ? 'run' : 'answer')}
                </span>
                <span
                  className="mt-1 block text-caption text-muted-foreground"
                  id={group + method + '-hint'}
                >
                  {t(agent ? 'runHint' : 'answerHint')}
                </span>
              </span>
            </label>
          )
        })}
      </div>
      <div
        id={group + '-availability'}
        role="status"
        className="text-caption text-muted-foreground"
      >
        {recommended ? t('recommended') : checking ? t('checking') : reason}
        {retry && (
          <Button
            type="button"
            className="min-h-11 whitespace-normal"
            variant="link"
            aria-disabled={checking}
            onClick={checking ? undefined : retry}
          >
            {t('checkAgain')}
          </Button>
        )}
      </div>
    </fieldset>
  )
}

export function EvaluationModelSelect({
  label,
  value,
  onChange,
  testId,
}: {
  readonly label: string
  readonly value: SkillEvaluationModelRole
  readonly onChange: (role: SkillEvaluationModelRole) => void
  readonly testId?: string
}) {
  const intro = useTranslations('skill.intake')
  return (
    <label className="grid min-w-0 gap-1">
      {label}
      <select
        data-testid={testId}
        className="min-h-11 min-w-0 rounded-md border bg-background px-2"
        value={value}
        onChange={(event) => {
          const next = event.target.value
          if (next === 'text_primary' || next === 'text_fallback') onChange(next)
        }}
      >
        <option value="text_primary">{intro('primary')}</option>
        <option value="text_fallback">{intro('fallback')}</option>
      </select>
    </label>
  )
}

export function RepeatSelect({
  agent,
  value,
  onChange,
  disabled,
}: {
  readonly agent: boolean
  readonly value: number
  readonly onChange: (count: number) => void
  readonly disabled?: boolean
}) {
  const intro = useTranslations('skill.intake')
  return (
    <label className="grid min-w-0 gap-1">
      {intro('repeats')}
      <select
        className="min-h-11 min-w-0 rounded-md border bg-background px-2"
        data-testid={agent ? 'agent-repeats' : undefined}
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(Number(event.target.value))}
      >
        {(agent ? [1, 2, 3] : [1, 2, 3, 4, 5]).map((n) => (
          <option key={n}>{n}</option>
        ))}
      </select>
    </label>
  )
}

export function AgentCaseChoices({
  set,
  indexes,
  onChange,
}: {
  readonly set: SkillEvaluationSet
  readonly indexes: readonly number[]
  readonly onChange: (indexes: number[]) => void
}) {
  const t = useTranslations('skill.detailDialog.evaluation.agent')
  const hint = useId()
  return (
    <fieldset aria-describedby={hint} className="min-w-0 space-y-2">
      <legend className="font-medium">{t('cases')}</legend>
      <p
        id={hint}
        role={indexes.length ? 'status' : 'alert'}
        className="text-caption text-muted-foreground"
      >
        {indexes.length
          ? t('casesSelected', { total: set.evals.length, count: indexes.length })
          : t('failures.invalid_case_indexes')}
      </p>
      <div className="max-h-60 divide-y overflow-y-auto rounded-lg border">
        {set.evals.map((item, index) => {
          const { input, negative } = draftCase(item)
          const checked = indexes.includes(index)
          const disabled = !checked && indexes.length >= 5
          return (
            <label
              key={index}
              className={cn(
                'flex min-h-11 min-w-0 items-start gap-2 p-2',
                disabled ? 'opacity-60' : 'cursor-pointer',
              )}
            >
              <Checkbox
                data-testid={`agent-case-${index}`}
                className="mt-0.5"
                checked={checked}
                disabled={disabled}
                aria-describedby={hint}
                onCheckedChange={(next) =>
                  onChange(
                    next
                      ? [...indexes, index].sort((a, b) => a - b)
                      : indexes.filter((value) => value !== index),
                  )
                }
              />
              <span className="min-w-0 text-caption">
                <span className="font-medium">{t('case', { number: index + 1 })}</span>
                {negative && <span className="ml-2 text-muted-foreground">{t('negative')}</span>}
                <span className="line-clamp-2 [overflow-wrap:anywhere]">{input.text}</span>
              </span>
            </label>
          )
        })}
      </div>
    </fieldset>
  )
}
