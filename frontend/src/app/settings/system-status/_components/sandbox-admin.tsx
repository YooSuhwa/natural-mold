'use client'

import { useState } from 'react'
import { useLocale, useTranslations } from 'next-intl'

import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Switch } from '@/components/ui/switch'
import type { SandboxAction, SandboxPolicy, SandboxView } from '@/lib/types/sandbox-admin'
import { useSandboxAdmin } from '@/lib/hooks/use-sandbox-admin'
import { formatDisplayDateTime, formatDisplayNumber } from '@/lib/utils/display-format'

const numbers = [
  ['max_count', 0, 128],
  ['reserve', 1, 8],
  ['warm_idle', 5, 86400],
  ['idle', 15, 3480],
  ['retention', 60, 3480],
] as const
const switches = ['enabled', 'reuse', 'warm'] as const
const states = ['running', 'ready', 'paused', 'standby', 'other'] as const

function Usage({ view }: { view: SandboxView }) {
  const locale = useLocale()
  const t = useTranslations('systemStatus.sandbox')
  const rows = view.environments
  if (!rows) return <p className="text-sm text-muted-foreground">{t('noSample')}</p>
  return (
    <div className="moldy-muted-panel space-y-3 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <strong className="text-sm">
          {t('usage', { used: rows.length, limit: view.policy.max_count || t('unlimited') })}
        </strong>
        <span className="text-xs text-muted-foreground">
          {t('checked', { time: formatDisplayDateTime(view.sampled_at, { locale }) })}
        </span>
      </div>
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-5">
        {states.map((state) => (
          <div key={state}>
            <dt className="text-xs text-muted-foreground">{t(`states.${state}`)}</dt>
            <dd className="font-semibold tabular-nums">
              {rows.filter((r) => r.state === state).length}
            </dd>
          </div>
        ))}
      </dl>
      {rows.length > 0 && (
        <details>
          <summary className="cursor-pointer py-2 text-sm">{t('resources')}</summary>
          <ul className="max-h-80 divide-y overflow-auto text-sm">
            {rows.map((row, i) => (
              <li key={row.key} className="grid gap-1 py-3 sm:grid-cols-2">
                <span>
                  {t('instance', { index: i + 1 })} · {t(`states.${row.state}`)}
                </span>
                <span>
                  {t('last', {
                    time: row.last_used
                      ? formatDisplayDateTime(row.last_used, { locale })
                      : t('unknown'),
                  })}
                </span>
                <span>
                  {row.cpu == null
                    ? t('noCpu')
                    : t('cpu', { value: formatDisplayNumber(row.cpu, { locale }) })}
                </span>
                <span>
                  {row.memory == null
                    ? t('noMemory')
                    : t('memory', {
                        value: formatDisplayNumber(row.memory / 1048576, {
                          locale,
                          maximumFractionDigits: 1,
                        }),
                      })}
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  )
}

type Draft = { policy: SandboxPolicy; revision: number; reset?: boolean }

export function SandboxAdmin() {
  const t = useTranslations('systemStatus.sandbox')
  const locale = useLocale()
  const { query, update, conflict } = useSandboxAdmin()
  const [draft, setDraft] = useState<Draft | null>(null)
  const [notice, setNotice] = useState<SandboxAction | null>(null)
  const view = query.data
  if (query.isError)
    return (
      <div className="flex flex-wrap items-center gap-2">
        <span role="alert">{t('loadError')}</span>
        <Button variant="outline" onClick={() => void query.refetch()}>
          {t('retry')}
        </Button>
      </div>
    )
  if (query.isPending) return <p className="text-muted-foreground">{t('loading')}</p>
  if (!view) return null
  const { policy, revision } = draft ?? view
  const changed = revision !== view.revision || conflict
  const invalid = policy.idle > policy.retention
  const edit = (patch: Partial<SandboxPolicy>) => {
    setDraft({ revision, policy: { ...policy, ...patch } })
    setNotice(null)
    update.reset()
  }
  const submit = (action: SandboxAction) => {
    setNotice(null)
    update.mutate(
      { action, revision, policy: action === 'save' ? policy : undefined },
      {
        onSuccess: () => {
          setDraft(null)
          setNotice(action)
        },
      },
    )
  }
  return (
    <SettingsSectionCard title={t('title')} description={t('description')}>
      <div className="space-y-5" data-testid="sandbox-admin">
        <Usage view={view} />
        <form
          className="space-y-4"
          onSubmit={(event) => {
            event.preventDefault()
            submit(draft?.reset ? 'reset' : 'save')
          }}
        >
          <fieldset disabled={update.isPending} className="grid min-w-0 gap-3 sm:grid-cols-3">
            {switches.map((key) => (
              <div
                key={key}
                className="flex min-h-11 items-center justify-between gap-2 text-sm font-medium"
              >
                <span id={`sandbox-${key}`}>{t(`fields.${key}`)}</span>
                <Switch
                  aria-labelledby={`sandbox-${key}`}
                  checked={policy[key]}
                  disabled={
                    !view.defaults[key] ||
                    (key !== 'enabled' && !policy.enabled) ||
                    (key === 'warm' && !policy.reuse)
                  }
                  onCheckedChange={(checked) => edit({ [key]: checked })}
                />
              </div>
            ))}
          </fieldset>
          <p className="text-sm text-muted-foreground">
            {!policy.enabled ? t('blocked') : !policy.reuse ? t('isolated') : t('scope')}
          </p>
          <fieldset
            disabled={update.isPending}
            className="grid min-w-0 gap-4 sm:grid-cols-2 lg:grid-cols-3"
          >
            {numbers.map(([key, min, max]) => (
              <label key={key} className="grid min-w-0 gap-1.5 text-sm">
                <span>{t(`fields.${key}`)}</span>
                <Input
                  name={key}
                  type="number"
                  inputMode="numeric"
                  step={1}
                  min={min}
                  max={max}
                  className="min-h-11"
                  required
                  placeholder={t('range', { min, max })}
                  value={Number.isNaN(policy[key]) ? '' : policy[key]}
                  onChange={(event) => edit({ [key]: event.currentTarget.valueAsNumber })}
                />
                <span className="text-xs text-muted-foreground">{t('range', { min, max })}</span>
              </label>
            ))}
          </fieldset>
          <p className="text-sm text-muted-foreground">{t('limits')}</p>
          {draft?.reset && (
            <p role="status" className="text-sm">
              {t('resetHint')}
            </p>
          )}
          {invalid && (
            <p role="alert" className="text-sm text-destructive">
              {t('order')}
            </p>
          )}
          {changed && (
            <p role="alert" className="text-sm text-destructive">
              {t('changed')}
            </p>
          )}
          {!changed && update.isError && (
            <p role="alert" className="text-sm text-destructive">
              {t('saveError')}
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <Button
              variant="outline"
              type="submit"
              disabled={update.isPending || changed || invalid || !draft}
            >
              {t('save')}
            </Button>
            {(draft || changed) && (
              <Button
                type="button"
                variant="ghost"
                disabled={update.isPending}
                onClick={() => {
                  setDraft(null)
                  update.reset()
                  void query.refetch()
                }}
              >
                {t('cancel')}
              </Button>
            )}
            <Button
              type="button"
              variant="outline"
              disabled={update.isPending || changed}
              onClick={() => {
                setDraft({ policy: view.defaults, revision: view.revision, reset: true })
                setNotice(null)
              }}
            >
              {t('reset')}
            </Button>
          </div>
        </form>
        <div className="flex flex-wrap items-center gap-3 border-t pt-4">
          <Button
            type="button"
            variant="outline"
            disabled={update.isPending || !!draft || changed}
            onClick={() => submit('clear')}
          >
            {t('clear')}
          </Button>
          <p className="flex-1 text-sm text-muted-foreground">{t('clearHint')}</p>
        </div>
        <p role="status" className="text-sm">
          {notice && t(`notice.${notice}`)}
        </p>
        <details>
          <summary className="cursor-pointer py-2 text-sm">{t('history')}</summary>
          {!view.history.length && <p className="text-sm text-muted-foreground">{t('empty')}</p>}
          <ul className="divide-y text-sm">
            {view.history.map((item) => (
              <li key={item.at} className="py-2">
                {formatDisplayDateTime(item.at, { locale })} · {t(`events.${item.action}`)}
                {item.fields.length > 0 && (
                  <div className="text-muted-foreground">
                    {item.fields.map((key) => t(`fields.${key}`)).join(', ')}
                  </div>
                )}
              </li>
            ))}
          </ul>
        </details>
      </div>
    </SettingsSectionCard>
  )
}
