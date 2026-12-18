'use client'
import { useState } from 'react'
import { useLocale, useTranslations } from 'next-intl'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { formatDisplayDateTime } from '@/lib/utils/display-format'
import { useIntakePolicy, type Policy } from '@/lib/hooks/use-intake-policy'

const options = {
  mode: ['off', 'observe', 'enforce'],
  caution: ['confirm', 'review', 'block'],
  do_not_install: ['review', 'block'],
  scripts: ['allow', 'review', 'block'],
  network: ['allow', 'listed', 'block'],
  github_scope: ['listed', 'any_public'],
} as const
const booleans = [
  'rescan_auto_hold',
  'stopped',
  'execution_stopped',
  'review_all',
  'evaluation_enabled',
] as const
const sources = ['upload', 'text', 'existing', 'marketplace', 'builder', 'github', 'attachment']
const split = (s: string) =>
  Array.from(
    new Set(
      s
        .split(/[\s,]+/)
        .filter(Boolean)
        .map((v) => v.toLowerCase()),
    ),
  )

export function SkillIntakePolicy({ tenantId, isAdmin }: { tenantId: string; isAdmin: boolean }) {
  const locale = useLocale()
  const t = useTranslations('skill.policy')
  const { read, update, operations, retry } = useIntakePolicy(tenantId, isAdmin)
  const [draft, set] = useState<{ policy: Policy; etag: string } | null>(null)
  const data = draft ?? read.data
  const p = data?.policy
  const etag = data?.etag
  function change(changes: Partial<Policy>) {
    if (p && etag) set({ policy: { ...p, ...changes }, etag })
  }
  return (
    <SettingsSectionCard title={t('title')} description={t('description')}>
      {p?.invalid && <p role="alert">{t('invalid')}</p>}
      {isAdmin && operations.data && (
        <details className="moldy-muted-panel p-3 text-body">
          <summary className="cursor-pointer">
            {t('health', {
              total: operations.data.total,
              holds: operations.data.holds,
              failures: operations.data.failures,
            })}
          </summary>
          {operations.data.held.map((item) => (
            <p key={item.id} className="mt-2 break-all">
              {t('attention', { id: item.id, state: t('state_' + item.state) })}
            </p>
          ))}
          {operations.data.failed.map((item) => (
            <div key={item.id} className="mt-2 flex flex-wrap items-center justify-between gap-2">
              <span>
                {t(item.source)} · {formatDisplayDateTime(item.created_at, { locale })} ·{' '}
                {item.id.slice(0, 8)}
              </span>
              <Button
                variant="outline"
                disabled={p?.stopped || retry.isPending}
                onClick={() => retry.mutate(item.id)}
              >
                {t('retry')}
              </Button>
            </div>
          ))}
          <Button variant="outline" onClick={() => void operations.refetch()}>
            {t('reload')}
          </Button>
        </details>
      )}
      {read.isError || update.isError || operations.isError || retry.isError ? (
        <p role="alert">
          {t('failed')}{' '}
          <Button
            variant="outline"
            onClick={() => {
              set(null)
              update.reset()
              retry.reset()
              void read.refetch()
            }}
          >
            {t('reload')}
          </Button>
        </p>
      ) : null}
      {p && etag && (
        <fieldset className="grid min-w-0 gap-3 text-body" disabled={!isAdmin || update.isPending}>
          <div className="grid gap-3 sm:grid-cols-2">
            {(Object.keys(options) as Array<keyof typeof options>).map((key) => (
              <label className="grid gap-1" key={key}>
                {t(key)}
                <select
                  aria-label={t(key)}
                  className="min-h-11 rounded-md border bg-background px-2"
                  value={p[key]}
                  onChange={(e) => change({ [key]: e.target.value })}
                >
                  {options[key].map((value) => (
                    <option key={value} value={value}>
                      {t(value)}
                    </option>
                  ))}
                </select>
              </label>
            ))}
          </div>
          <fieldset>
            <legend>{t('sources')}</legend>
            <div className="flex flex-wrap gap-x-4">
              {sources.map((key) => (
                <label key={key} className="flex min-h-11 items-center gap-2">
                  <Checkbox
                    checked={p.sources.includes(key)}
                    onCheckedChange={(v) =>
                      change({
                        sources: v ? [...p.sources, key] : p.sources.filter((s) => s !== key),
                      })
                    }
                  />
                  {t(key)}
                </label>
              ))}
            </div>
          </fieldset>
          {(['repositories', 'domains', 'always_block_rules'] as const).map((k) => (
            <label className="grid gap-1" key={k}>
              {t(k)}
              <Textarea
                key={read.data?.etag}
                defaultValue={p[k].join('\n')}
                onChange={(e) =>
                  change({
                    [k]:
                      k === 'always_block_rules'
                        ? split(e.target.value).map((v) => v.toUpperCase())
                        : split(e.target.value),
                  })
                }
              />
            </label>
          ))}
          {booleans.map((key) => (
            <label key={key} className="flex min-h-11 items-center gap-2">
              <Checkbox checked={p[key]} onCheckedChange={(v) => change({ [key]: Boolean(v) })} />
              {t(key)}
            </label>
          ))}
          {isAdmin && (
            <Button
              variant="outline"
              disabled={!draft && !p.invalid}
              onClick={() => update.mutate({ data: p, etag }, { onSuccess: () => set(null) })}
            >
              {t('save')}
            </Button>
          )}
          {update.isSuccess && !draft && <p role="status">{t('saved')}</p>}
          {isAdmin && (
            <details className="moldy-muted-panel p-3">
              <summary className="cursor-pointer">{t('exceptions')}</summary>
              {read.data?.exceptions.map((item) => (
                <div key={item.id} className="my-2 flex flex-wrap items-center gap-2">
                  <span>
                    {item.rule} · {item.reason} ·{' '}
                    {formatDisplayDateTime(item.expires_at, { locale })}
                  </span>
                  <Button
                    variant="outline"
                    disabled={!!draft}
                    onClick={() => update.mutate({ etag, remove: item.id })}
                  >
                    {t('revoke')}
                  </Button>
                </div>
              ))}
              <form
                className="mt-3 grid gap-2"
                onSubmit={(e) => {
                  e.preventDefault()
                  const form = e.currentTarget
                  const fields = new FormData(form)
                  const get = (name: string) => String(fields.get(name) ?? '').trim()
                  update.mutate(
                    {
                      etag,
                      data: {
                        id: crypto.randomUUID(),
                        org_id: get('org_id'),
                        rule: get('rule'),
                        source: get('source'),
                        content_hash: get('content_hash'),
                        profile_digest: get('profile_digest'),
                        fingerprint: get('fingerprint'),
                        reason: get('reason'),
                        expires_at: new Date(get('expires_at')).toISOString(),
                      },
                    },
                    { onSuccess: () => form.reset() },
                  )
                }}
              >
                {[
                  'org_id',
                  'source',
                  'content_hash',
                  'profile_digest',
                  'fingerprint',
                  'rule',
                  'reason',
                  'expires_at',
                ].map((k) => (
                  <label key={k}>
                    {t(k)}
                    <Input
                      required
                      name={k}
                      type={k === 'expires_at' ? 'datetime-local' : 'text'}
                    />
                  </label>
                ))}
                <Button type="submit" variant="outline" disabled={!!draft}>
                  {t('add')}
                </Button>
              </form>
            </details>
          )}
        </fieldset>
      )}
    </SettingsSectionCard>
  )
}
