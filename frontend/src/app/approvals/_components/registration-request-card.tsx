'use client'

import { useState } from 'react'
import { useFormatter, useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { ApiError } from '@/lib/api/client'
import { useRequestDecision } from '@/lib/hooks/use-request-decision'
import { ConfirmRejection } from '@/components/approvals/confirm-rejection'
import { Skeleton } from '@/components/ui/skeleton'
import { hashKey } from '@tanstack/react-query'
import type { ApprovalView } from '@/lib/types/approval'

const NOTE_MAX = 200
const REASONS = ['new', 'changed', 'tools'] as const
const CHANGES = ['new', 'changed'] as const

interface CardTool {
  key: string
  name: string
  description: string | null
  readOnly: boolean
  change: (typeof CHANGES)[number] | null
}

function text(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null
}

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' ? (value as Record<string, unknown>) : {}
}

function texts(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === 'string')
    : []
}

function oneOf<T extends string>(value: unknown, allowed: readonly T[]): T | null {
  return allowed.find((item) => item === value) ?? null
}

function cardTools(value: unknown): CardTool[] {
  if (!Array.isArray(value)) return []
  const tools: CardTool[] = []
  for (const [index, item] of value.entries()) {
    if (item === null || typeof item !== 'object') continue
    const row = record(item)
    const name = text(row.name)
    if (!name) continue
    tools.push({
      key: text(row.id) ?? `${index}-${name}`,
      name,
      description: text(row.description),
      readOnly: row.read_only === true,
      change: oneOf(row.change, CHANGES),
    })
  }
  return tools
}

type RegistrationProps = { request: ApprovalView; checkingAccess?: boolean }
export function RegistrationRequestCard(props: RegistrationProps) {
  return <RegistrationFields key={hashKey([props.request])} {...props} />
}
function RegistrationFields({ request, checkingAccess }: RegistrationProps) {
  const approval = useTranslations('chat.approval')
  const t = useTranslations('approvals')
  const tr = useTranslations('approvals.registration')
  const format = useFormatter()
  const decide = useRequestDecision(request, checkingAccess)
  const [note, setNote] = useState('')
  if (checkingAccess) return <Skeleton className="h-24 w-full" />
  const pending =
    decide.pending &&
    request.source === 'registration' &&
    request.actions[0]?.name === 'registration_review' &&
    request.actions.length === 1
  const args = record(request.actions[0]?.args)
  const reason = oneOf(args.reason, REASONS)
  const tools = cardTools(args.tools)
  const command = [text(args.command), ...texts(args.args)].filter(Boolean).join(' ')
  const credential = text(args.credential)
  const headerKeys = texts(args.header_keys)
  const envKeys = texts(args.env_keys)
  const fields: [string, string | null][] = [
    [tr('registrant'), text(args.registrant) ?? tr('unknownRegistrant')],
    [tr('transport'), text(args.transport)],
    [tr('url'), text(args.url)],
    [tr('command'), command || null],
    [tr('definition'), text(args.definition_key)],
    [tr('toolDescription'), text(args.description)],
    [
      tr('credential'),
      credential
        ? `${credential} · ${tr(args.credential_mode === 'per_user' ? 'credentialPerUser' : 'credentialShared')}`
        : tr('noCredential'),
    ],
    [tr('headerKeys'), headerKeys.length ? headerKeys.join(', ') : null],
    [tr('envKeys'), envKeys.length ? envKeys.join(', ') : null],
  ]

  const submit = (type: 'approve' | 'reject') =>
    decide.submit([{ type, message: note.trim() || undefined }], {
      onSuccess: () => toast.success(tr(type === 'approve' ? 'approved' : 'rejected')),
      onError: (error) => {
        const code = error instanceof ApiError ? error.code : ''
        toast.error(code === 'approval_stale' ? tr('stale') : t('errors.generic'))
      },
    })

  return (
    <SettingsSectionCard title={request.agent_name || text(args.title) || tr('unnamed')}>
      <div className="mb-3 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <Badge variant="outline">{t('source.registration')}</Badge>
        <Badge variant="outline">
          {tr(request.resource_type === 'tool' ? 'type.tool' : 'type.mcp_server')}
        </Badge>
        {reason ? <Badge variant="outline">{tr(`reason.${reason}`)}</Badge> : null}
        <Badge variant={pending ? 'secondary' : 'outline'}>{t(`status.${request.status}`)}</Badge>
        {pending ? (
          <span role="timer" aria-live="off">
            {approval('expiresIn')} {decide.formatted}
          </span>
        ) : request.decided_at ? (
          <span>{format.relativeTime(new Date(request.decided_at), new Date())}</span>
        ) : null}
      </div>
      {request.status === 'pending' && decide.expired && (
        <p role="status">
          {approval(decide.invalid ? 'deadlineUnknown' : 'expired')} ·{' '}
          {approval('checkingDeadline')}
        </p>
      )}
      <dl className="space-y-1.5 text-xs">
        {fields.map(([label, value]) =>
          value ? (
            <div key={label} className="flex flex-col gap-x-4 sm:flex-row">
              <dt className="shrink-0 text-muted-foreground sm:w-28">{label}</dt>
              <dd className="min-w-0 whitespace-pre-wrap break-all text-foreground">{value}</dd>
            </div>
          ) : null,
        )}
      </dl>
      {tools.length > 0 ? (
        <div className="mt-3 space-y-1.5">
          <p className="text-xs font-medium">{tr('tools', { count: tools.length })}</p>
          <ul className="max-h-72 space-y-1.5 overflow-auto">
            {tools.map((tool) => (
              <li key={tool.key} className="rounded-lg border bg-background p-2 text-xs">
                <div className="flex flex-wrap items-center gap-1.5">
                  <code className="font-medium">{tool.name}</code>
                  {tool.readOnly ? <Badge variant="outline">{tr('readOnly')}</Badge> : null}
                  {tool.change ? (
                    <Badge variant="secondary">{tr(`change.${tool.change}`)}</Badge>
                  ) : null}
                </div>
                {tool.description ? (
                  <p className="mt-1 whitespace-pre-wrap break-words text-muted-foreground">
                    {tool.description}
                  </p>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {pending && decide.unconfirmed && <p role="alert">{approval('unconfirmed')}</p>}
      {pending && (decide.canChoose('approve') || decide.canChoose('reject')) ? (
        <div className="mt-4 space-y-2">
          <Textarea
            aria-label={tr('noteLabel')}
            placeholder={tr('notePlaceholder')}
            maxLength={NOTE_MAX}
            rows={2}
            value={note}
            disabled={decide.isPending}
            onChange={(event) => setNote(event.target.value)}
          />
          <div className="flex flex-wrap justify-end gap-2">
            {decide.canChoose('reject') && (
              <ConfirmRejection
                busy={decide.isPending}
                label={t('decision.reject')}
                subject={request.agent_name || text(args.title) || tr('unnamed')}
                onConfirm={() => submit('reject')}
              />
            )}
            {decide.canChoose('approve') && (
              <Button
                size="sm"
                variant="outline"
                disabled={decide.isPending}
                onClick={() => submit('approve')}
              >
                {t('decision.approve')}
              </Button>
            )}
          </div>
        </div>
      ) : (request.status === 'approved' || request.status === 'rejected') && request.reason ? (
        <p className="mt-3 whitespace-pre-wrap break-words text-xs text-muted-foreground">
          {tr('note', { note: request.reason })}
        </p>
      ) : null}
    </SettingsSectionCard>
  )
}
