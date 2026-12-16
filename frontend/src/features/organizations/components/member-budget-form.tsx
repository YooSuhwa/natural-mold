'use client'

import { useId, useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { FormFieldShell } from '@/components/shared/form-field-shell'
import { ApiError } from '@/lib/api/errors'
import type { MemberLimitChanges, VersionedUsageLimit } from '@/lib/types/org-governance'
import { exceeds, savedAmount, toAmount, usd } from '../lib/amount'
import { useOrgErrorMessage } from '../lib/error-message'

type Period = 'week' | 'month'
const periods = ['week', 'month'] as const

function stored(view: VersionedUsageLimit, defaults: boolean) {
  return {
    week: savedAmount(defaults ? view.default_member_weekly_limit : view.weekly_spend_limit),
    month: savedAmount(defaults ? view.default_member_limit : view.monthly_spend_limit),
  }
}

interface Props {
  view: VersionedUsageLimit
  defaults?: boolean
  editable: boolean
  pending: boolean
  save: (changes: MemberLimitChanges, version: string) => Promise<unknown>
  refresh: () => Promise<unknown>
  onCancel?: () => void
  onSaved?: () => void
}

export function MemberBudgetForm({
  view,
  defaults = false,
  editable,
  pending,
  save,
  refresh,
  onCancel,
  onSaved,
}: Props) {
  const t = useTranslations('orgAdmin.budgetForm')
  const orgError = useOrgErrorMessage()
  const id = useId()
  const [base, setBase] = useState<VersionedUsageLimit | null>(null)
  const [draft, setDraft] = useState<MemberLimitChanges>({})
  const [conflict, setConflict] = useState(false)
  const baseline = stored(base ?? view, defaults)
  const weeklyLocked = view.weekly_limits_writable !== true
  const fields = { ...baseline, ...draft }
  if (weeklyLocked && draft.week != null) fields.week = baseline.week
  const cap = savedAmount(defaults ? view.member_default_cap : view.parent_limit)
  const inherited = defaults ? undefined : view.member_defaults
  const review = conflict || (base !== null && base.version !== view.version)
  const values = { week: toAmount(fields.week), month: toAmount(fields.month) }
  const overCap = values.month !== baseline.month && exceeds(values.month, cap)
  const invalid = periods.some((period) => fields[period] !== null && values[period] === null)
  const changes: MemberLimitChanges = {}
  for (const period of periods) {
    if (values[period] !== baseline[period]) changes[period] = values[period]
  }
  const effectiveWeek = fields.week === null ? savedAmount(inherited?.week) : values.week
  const effectiveMonth = fields.month === null ? savedAmount(inherited?.month) : values.month
  const cannotSave = !view.version || !Object.keys(changes).length || invalid || overCap || pending

  function edit(period: Period, value: string | null) {
    setBase((current) => current ?? view)
    setDraft((current) => ({ ...current, [period]: value }))
  }

  async function submit() {
    const version = (base ?? view).version
    if (!version || cannotSave || review || !editable) return
    try {
      await save(changes, version)
      setBase(null)
      setDraft({})
      toast.success(t('saved'))
      onSaved?.()
    } catch (error) {
      if (error instanceof ApiError && error.code === 'stale_version') {
        setConflict(true)
        await refresh()
      } else if (error instanceof ApiError && error.code === 'weekly_limits_not_enabled') {
        toast.error(t('weeklyLocked'))
        await refresh()
      } else {
        toast.error(orgError(error))
      }
    }
  }

  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault()
        void submit()
      }}
    >
      {periods.map((period) => {
        const active = fields[period] !== null
        const weekly = period === 'week'
        const locked = weekly && weeklyLocked
        const inputId = `${id}-${period}`
        const title = t(
          defaults ? (weekly ? 'defaultWeek' : 'defaultMonth') : weekly ? 'ownWeek' : 'ownMonth',
        )
        const error =
          active && values[period] === null
            ? t('invalid')
            : !weekly && overCap
              ? t('overCap')
              : undefined
        return (
          <div key={period} className="space-y-2">
            <div className="flex items-center gap-2">
              <Checkbox
                id={`${inputId}-enabled`}
                checked={active}
                disabled={!editable || pending || (locked && baseline.week === null)}
                onCheckedChange={(checked) =>
                  edit(period, checked === true ? (locked ? baseline.week : '') : null)
                }
              />
              <label htmlFor={`${inputId}-enabled`} className="text-sm font-medium">
                {title}
              </label>
            </div>
            {active ? (
              <FormFieldShell id={inputId} label={t('amount', { period: title })} error={error}>
                <Input
                  id={inputId}
                  inputMode="decimal"
                  value={fields[period] ?? ''}
                  readOnly={!editable || locked}
                  disabled={pending}
                  aria-invalid={!!error}
                  aria-describedby={error ? `${inputId}-error` : undefined}
                  onChange={(event) => edit(period, event.target.value)}
                />
              </FormFieldShell>
            ) : (
              <p className="text-sm text-muted-foreground">
                {defaults
                  ? t('unset')
                  : t('inherited', { amount: usd(inherited?.[period]) ?? t('unset') })}
              </p>
            )}
            {!weekly && cap !== null && (
              <p className="text-xs text-muted-foreground">
                {t('cap', { amount: usd(cap) ?? '' })}
              </p>
            )}
            {locked && <p className="text-xs text-muted-foreground">{t('weeklyLocked')}</p>}
          </div>
        )
      })}
      {exceeds(effectiveWeek, effectiveMonth) && (
        <p role="status" className="text-sm text-status-warn">
          {t('weekAboveMonth')}
        </p>
      )}
      {review && (
        <div role="alert" className="space-y-2">
          <p>
            {t('conflict', {
              week: usd(stored(view, defaults).week) ?? t('unset'),
              month: usd(stored(view, defaults).month) ?? t('unset'),
            })}
          </p>
          <Button
            type="button"
            variant="outline"
            disabled={pending}
            onClick={async () => {
              if (base?.version === view.version) {
                await refresh()
                return
              }
              setBase(view)
              setConflict(false)
            }}
          >
            {t('review')}
          </Button>
        </div>
      )}
      <div className="flex justify-end gap-2">
        {onCancel && (
          <Button type="button" variant="outline" disabled={pending} onClick={onCancel}>
            {t('cancel')}
          </Button>
        )}
        {editable && (
          <Button
            type="submit"
            variant={defaults ? 'outline' : 'default'}
            disabled={!!cannotSave || review}
          >
            {defaults ? t('saveDefaults') : t('save')}
          </Button>
        )}
      </div>
    </form>
  )
}
