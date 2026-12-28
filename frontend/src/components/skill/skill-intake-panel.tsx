'use client'
import { formatDisplayDateTime } from '@/lib/utils/display-format'
import { useState } from 'react'
import Link from 'next/link'
import { useSearchParams } from 'next/navigation'
import { useLocale, useTranslations, useNow } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Checkbox } from '@/components/ui/checkbox'
import {
  type Intake,
  type OwnerCheck,
  useInspection,
  useIntakeAction,
  useIntakes,
} from '@/lib/hooks/use-skill-intakes'

function OwnerCheckNote({ check }: { check: OwnerCheck }) {
  const locale = useLocale()
  const t = useTranslations('skill.intake.ownerCheck')
  const operation = useTranslations('skill.detailDialog.history.operation')
  return (
    <div className="space-y-1">
      <p className="font-medium">{t('title')}</p>
      <ul className="space-y-1">
        {check.changes.map((change) => (
          <li key={change.revision_id}>
            {t('change', {
              number: change.number,
              name: change.changed_by ?? t('unknownMember'),
              operation: operation(change.operation),
              date: formatDisplayDateTime(change.created_at, { locale }),
            })}
            {change.files.length > 0 && (
              <span className="block text-caption text-muted-foreground">
                {change.files.join(', ')}
              </span>
            )}
          </li>
        ))}
      </ul>
      {check.never_asks && <p>{t('neverAsks')}</p>}
    </div>
  )
}

export function IntakeCard({ row, done }: { row: Intake; done?: (skillId: string) => void }) {
  const locale = useLocale()
  const t = useTranslations('skill.intake')
  const action = useIntakeAction()
  const overwrite = row.source.install_mode === 'overwrite_existing'
  const info = row.inspection
  const ownerCheck = row.owner_check
  const reasons = row.decision_reasons?.filter((reason) => reason !== 'owner_check')
  const [confirmed, confirm] = useState('')
  const [note, setNote] = useState('')
  const [selection, select] = useState('')
  const expired = Date.parse(row.expires_at) <= useNow({ updateInterval: 1000 }).getTime()
  function send(kind: string) {
    const isCommit = ['commit', 'confirm_and_commit'].includes(kind)
    const body =
      kind === 'select'
        ? { path: selection, commit: row.source.commit }
        : {
            ...(kind === 'review-request' && note.trim() ? { note: note.trim() } : {}),
            decision_digest: row.decision_digest,
            report_digest: row.report_digest,
            confirmed: confirmed === row.decision_digest,
          }
    action.mutate(
      {
        path: '/' + row.id + (kind === 'cancel' ? '' : '/' + (isCommit ? 'commit' : kind)),
        body,
        cancel: kind === 'cancel',
      },
      {
        onSuccess: (result) => {
          if (result && 'skill_id' in result && typeof result.skill_id === 'string')
            done?.(result.skill_id)
        },
      },
    )
  }
  return (
    <section className="grid min-w-0 gap-3 rounded-lg border bg-card p-4 text-body [overflow-wrap:anywhere]">
      <div className="flex flex-wrap justify-between gap-2">
        <strong>{row.source.name || row.source.kind}</strong>
        <span role="status">
          {t(row.state)}{' '}
          {row.state === 'inspecting' && t('progress', { percent: row.progress ?? 0 })}
        </span>
      </div>
      {row.created_at && (
        <p>{t('submitted', { date: formatDisplayDateTime(row.created_at, { locale }) })}</p>
      )}
      {row.source.count && (
        <p>
          {t('packageInfo', {
            count: row.source.count,
            size: row.source.size ?? 0,
            version: row.source.version || '—',
          })}
        </p>
      )}
      {row.source.install_mode && (
        <p>
          {t('marketVersion', { version: row.source.market_version || row.source.version || '—' })}
          {' · '}
          {overwrite
            ? t('overwriteTarget', { id: row.source.installed_id || row.source.name || '—' })
            : row.source.install_mode === 'new_copy'
              ? t('newCopy')
              : t('installOrReuse')}
        </p>
      )}
      {row.source.repo && (
        <p className="break-all">
          {row.source.repo}/{row.source.path}
        </p>
      )}
      {!!row.source.required_connections?.length && (
        <p>{t('requiredConnections', { list: row.source.required_connections.join(', ') })}</p>
      )}
      {row.source.commit && <code className="text-caption">{row.source.commit}</code>}
      {ownerCheck && (
        <>
          <OwnerCheckNote check={ownerCheck} />
          <Link
            href={`/skills/${ownerCheck.skill_id}/versions`}
            className="justify-self-start underline"
          >
            {t('ownerCheck.compare')}
          </Link>
        </>
      )}
      {info && (
        <>
          <p>
            {t('report', {
              score: info.score ?? '—',
              scripts: info.scripts,
              issues: info.total_findings,
            })}
          </p>
          {info.allowed_tools?.length ? (
            <p className="break-words">
              {t('allowedTools', { list: info.allowed_tools.join(', ') })}
            </p>
          ) : null}
          {info.recommendation && <p>{t('recommendation', { value: info.recommendation })}</p>}
          {row.fingerprint && (
            <details>
              <summary className="min-h-11 cursor-pointer">{t('evidence')}</summary>
              <p>
                {t('origin', {
                  kind: row.source.origin ?? row.source.kind,
                  version: row.policy_version ?? '—',
                })}
              </p>
              <p>
                {t('tree')} <code>{row.content_hash}</code>
              </p>
              <p>
                {t('declaration')} <code>{row.profile_digest}</code>
              </p>
              <p>
                {t('inspector')} <code>{row.fingerprint}</code>
              </p>
            </details>
          )}
          {!!info.environment?.length && (
            <p>{t('environment', { list: info.environment.join(', ') })}</p>
          )}
          {!!row.exceptions?.length && (
            <p>{t('exceptionCount', { count: row.exceptions.length })}</p>
          )}
          {!!reasons?.length && <p>{t('reasons', { list: reasons.join(', ') })}</p>}
          {row.allowed_actions.includes('review-request') && (
            <label>
              {t('note')}
              <Input maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
            </label>
          )}
          {info.domains.length > 0 && <p>{t('domains', { list: info.domains.join(', ') })}</p>}
          {!info.complete && (
            <div role="status" className="space-y-1 break-words">
              <p>{t('incomplete')}</p>
              {info.missing_checks.includes('scanner_failed') && <p>{t('setupInspector')}</p>}
              {info.missing_checks.some((code) => code.startsWith('osv_')) && (
                <p>{t('setupOsv')}</p>
              )}
              {info.missing_checks.includes('unresolved_dependency') && (
                <p>{t('pinDependencies')}</p>
              )}
              <p className="text-caption">{info.missing_checks.join(', ')}</p>
            </div>
          )}
          {info.findings.length > 0 && (
            <details>
              <summary className="min-h-11 cursor-pointer">{t('findings')}</summary>
              <ul className="space-y-1">
                {info.findings.map((item, i) => (
                  <li key={i}>
                    {item.severity} · {item.rule_id} · {item.file}
                  </li>
                ))}
              </ul>
            </details>
          )}
          {row.decision && <p className="font-medium">{t(row.decision)}</p>}
        </>
      )}
      {row.allowed_actions.includes('select') && (
        <fieldset>
          <legend>{t('selectHint')}</legend>
          {row.candidates.map((path) => (
            <label key={path} className="flex min-h-11 items-center gap-2">
              <input
                aria-label={path}
                type="radio"
                name={row.id}
                checked={selection === path}
                onChange={() => select(path)}
              />
              {path}
            </label>
          ))}
        </fieldset>
      )}
      {row.allowed_actions.includes('confirm_and_commit') && (
        <label className="flex min-h-11 items-center gap-2">
          <Checkbox
            checked={confirmed === row.decision_digest}
            onCheckedChange={(v) => confirm(v ? (row.decision_digest ?? '') : '')}
          />
          {t(overwrite ? 'overwriteAck' : ownerCheck ? 'ownerCheck.ack' : 'ack')}
        </label>
      )}
      <p className="text-caption text-muted-foreground">
        {t('expires', { date: formatDisplayDateTime(row.expires_at, { locale }) })}
      </p>
      <div className="flex flex-wrap gap-2">
        {row.allowed_actions
          .filter((k) => k !== 'unpack-to-draft')
          .map((k) => (
            <Button
              key={k}
              variant="outline"
              disabled={
                expired ||
                action.isPending ||
                (k === 'select' && !selection) ||
                (k === 'confirm_and_commit' && confirmed !== row.decision_digest)
              }
              onClick={() => send(k)}
            >
              {k === 'confirm_and_commit' && overwrite
                ? t('overwriteAction')
                : k === 'confirm_and_commit' && ownerCheck
                  ? t('ownerCheck.confirm')
                  : t(k)}
            </Button>
          ))}
      </div>
      {action.isError && <p role="alert">{t('failure')}</p>}
    </section>
  )
}

export function SkillIntakes() {
  const t = useTranslations('skill.intake')
  const requested = useSearchParams().get('intake') ?? ''
  const requestId = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(requested)
    ? requested.toLowerCase()
    : undefined
  const { data, options, isError, refetch, pinned, hasNextPage, fetchNextPage, isFetching } =
    useIntakes(requestId)
  const action = useIntakeAction()
  const [ref, setRef] = useState('')
  const [url, setUrl] = useState('')
  const [consent, setConsent] = useState('')
  if (!options.enforced) return null
  const setupRequired = options.data?.inspector_configured === false && !options.data.stopped
  const rows =
    data?.filter((row) => !['canceled', 'committed', 'expired'].includes(row.state)) ?? []
  return (
    <details
      className="moldy-muted-panel mb-3 max-h-96 shrink-0 overflow-auto p-3"
      open={setupRequired || rows.length > 0 || !!requestId || undefined}
    >
      <summary className="min-h-11 cursor-pointer text-body font-medium">
        {t('title', { count: rows.length })}
      </summary>
      <div className="mt-3 grid min-w-0 gap-3">
        {setupRequired && <p role="status">{t('setupInspector')}</p>}
        {pinned.isError && <p role="alert">{t('requestUnavailable')}</p>}
        {isError ? (
          <Button variant="outline" onClick={() => void refetch()}>
            {t('retry')}
          </Button>
        ) : rows.length === 0 ? (
          <p className="text-caption">{t('empty')}</p>
        ) : (
          rows.map((row) => <IntakeCard key={row.id} row={row} />)
        )}
        {data?.some((row) => ['canceled', 'committed', 'expired'].includes(row.state)) && (
          <details
            open={
              (pinned.data && ['canceled', 'committed', 'expired'].includes(pinned.data.state)) ||
              undefined
            }
          >
            <summary className="min-h-11 cursor-pointer text-body">{t('closedRequests')}</summary>
            <div className="mt-2 grid gap-2">
              {data
                .filter((row) => ['canceled', 'committed', 'expired'].includes(row.state))
                .map((row) => (
                  <IntakeCard key={row.id} row={row} />
                ))}
            </div>
          </details>
        )}
        {hasNextPage && (
          <Button variant="outline" disabled={isFetching} onClick={() => void fetchNextPage()}>
            {t('olderRequests')}
          </Button>
        )}
        {!options.data?.stopped && options.data?.sources.includes('attachment') && (
          <label className="grid gap-2">
            {t('attachmentFile')}
            <Input
              type="file"
              accept=".skill,.zip"
              disabled={action.isPending}
              onChange={(e) => {
                const file = e.target.files?.[0]
                if (file) action.mutate({ path: '/attachment', body: file })
                e.target.value = ''
              }}
            />
          </label>
        )}
        {action.isError && <p role="alert">{t('failure')}</p>}
        {options.data?.stopped ? (
          <p>{t('stopped')}</p>
        ) : (
          options.data?.sources.includes('github') && (
            <details>
              <summary className="min-h-11 cursor-pointer text-body">{t('github')}</summary>
              <div className="grid gap-2">
                <label className="grid gap-2 text-body">
                  {t('github')}
                  <Input
                    type="url"
                    value={url}
                    onChange={(e) => {
                      setUrl(e.target.value)
                      setConsent('')
                    }}
                    placeholder={t('url')}
                  />
                </label>
                <label className="grid gap-2 text-body">
                  {t('branch')}
                  <Input
                    value={ref}
                    onChange={(e) => {
                      setRef(e.target.value)
                      setConsent('')
                    }}
                  />
                </label>
                <label className="flex min-h-11 items-center gap-2 text-body">
                  <Checkbox
                    checked={!!url && consent === url}
                    onCheckedChange={(v) => setConsent(v ? url : '')}
                    disabled={!url}
                  />
                  {t('githubConsent')}
                </label>
                <Button
                  className="justify-self-start"
                  variant="outline"
                  disabled={!url || url !== consent || action.isPending}
                  onClick={() =>
                    action.mutate(
                      {
                        path: '/github',
                        body: { url, ref: ref.trim() || undefined, external_consent: true },
                      },
                      {
                        onSuccess: () => {
                          setUrl('')
                          setRef('')
                          setConsent('')
                        },
                      },
                    )
                  }
                >
                  {t('inspect')}
                </Button>
              </div>
            </details>
          )
        )}
      </div>
    </details>
  )
}

export function InstalledInspection({
  skillId,
  isOwner = true,
}: {
  skillId: string
  isOwner?: boolean
}) {
  const t = useTranslations('skill.intake')
  const locale = useLocale()
  const { data } = useInspection(skillId)
  const action = useIntakeAction()
  if (!data) return null
  return (
    <div className="flex flex-wrap items-center gap-2 border-b px-3 py-2 text-body" role="status">
      <strong>{t(data.hold_state)}</strong>
      {data.quality && (
        <span>{t('quality', { grade: data.quality.grade, score: data.quality.score })}</span>
      )}
      {data.grace_until && (
        <span>
          {t('graceUntil', { date: formatDisplayDateTime(data.grace_until, { locale }) })}
        </span>
      )}
      {!!data.history?.length && (
        <details>
          <summary className="min-h-11 cursor-pointer">{t('history')}</summary>
          {data.history.map((v) => (
            <p key={v.revision_id}>
              #{v.number} · {t(v.state)}
            </p>
          ))}
          {!!data.unresolved_usage && <p>{t('unresolved', { count: data.unresolved_usage })}</p>}
        </details>
      )}
      {isOwner && data.owner_check && <OwnerCheckNote check={data.owner_check} />}
      {isOwner && data.hold_state !== 'active' && (
        <Link
          href={data.intake_id ? `/skills?intake=${data.intake_id}` : '/skills'}
          className="underline"
        >
          {t(data.owner_check ? 'ownerCheck.open' : 'resume')}
        </Link>
      )}
      {isOwner && (
        <Button
          variant="outline"
          disabled={action.isPending}
          onClick={() => action.mutate({ path: `/api/skills/${skillId}/inspection/rescan` })}
        >
          {t('rescan')}
        </Button>
      )}
      {action.isError && <span role="alert">{t('failure')}</span>}
    </div>
  )
}
