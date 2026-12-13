'use client'

import Link from 'next/link'
import { useState, type FormEvent } from 'react'
import { useTranslations } from 'next-intl'
import { useMutation } from '@tanstack/react-query'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { PageShell } from '@/components/shared/page-shell'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { API_BASE, apiFetch } from '@/lib/api/client'
import {
  useRoom,
  useRoomParticipants,
  useRoomQuery,
  useRoomsAvailability,
} from '@/lib/hooks/use-rooms'

type Kind = 'schedule' | 'webhook'
type Automation = {
  id: string
  agent_id: string
  name: string | null
  kind: Kind
  status: 'active' | 'paused' | 'finished' | 'revoked'
  max_cost_usd: string
  next_fire_at: string | null
}
type Occurrence = { automation_id: string; occurrence_id: string; message_id: string }
type Connection = { id: string; name: string | null; required: boolean }
type Created = { automation: Automation; token: string | null }

export function RoomAutomations({ roomId }: { roomId: string }) {
  const scope = useRoomsAvailability()
  const room = useRoom(roomId)
  const t = useTranslations('roomAutomation')
  const link = <Link href={'/projects/' + roomId}>{t('back')}</Link>
  return (
    <PageShell title={t('title')} description={room.data?.name ?? undefined} action={link}>
      {room.isError ? (
        <ApiErrorState error={room.error} onRetry={() => void room.refetch()} />
      ) : room.data?.permissions.includes('can_manage_work') && !room.data.archived_at ? (
        <RoomTriggers key={[scope.orgId, scope.userId, roomId].join('/')} roomId={roomId} />
      ) : (
        <p>{t(room.isPending ? 'loading' : 'unavailable')}</p>
      )}
    </PageShell>
  )
}

function RoomTriggers({ roomId }: { roomId: string }) {
  const t = useTranslations('roomAutomation')
  const base = '/api/rooms/' + roomId + '/automations'
  const roster = useRoomParticipants(roomId)
  const catalog = useRoomQuery(['automations', roomId], async (signal) => {
    const [triggers, agents, recent] = await Promise.all([
      apiFetch<Automation[]>(base, { signal, cache: 'no-store' }),
      apiFetch<string[]>(base + '/agents', { signal, cache: 'no-store' }),
      apiFetch<Occurrence[]>(base + '/occurrences', { signal, cache: 'no-store' }),
    ])
    return { triggers, agents, recent }
  })
  const [agent, selectAgent] = useState('')
  const [kind, setKind] = useState<Kind>('schedule')
  const [timing, setTiming] = useState('once')
  const [selected, setSelected] = useState<string[]>([])
  const [issued, setIssued] = useState<Created | null>(null)
  const connections = useRoomQuery(
    ['automation-connections', roomId, agent],
    (signal) =>
      apiFetch<Connection[]>(base + '/agents/' + agent + '/connections', {
        signal,
        cache: 'no-store',
      }),
    !!agent,
  )
  const create = useMutation({
    mutationFn: (body: Record<string, unknown>) =>
      apiFetch<Created>(base, { method: 'POST', body: JSON.stringify(body) }),
    onSuccess: (result) => {
      setIssued(result.token ? result : null)
      void catalog.refetch()
    },
  })
  const stop = useMutation({
    mutationFn: (id: string) => apiFetch<Automation>(base + '/' + id + '/stop', { method: 'POST' }),
    onSuccess: (result) => {
      if (issued?.automation.id === result.id) setIssued(null)
      void catalog.refetch()
    },
  })
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    const value = String(fields.get('timing') ?? '')
    const config =
      timing === 'once' && kind === 'schedule'
        ? { at: new Date(value).toISOString() }
        : timing === 'interval'
          ? { minutes: Number(value) }
          : { expression: value }
    create.mutate({
      name: fields.get('name'),
      instruction: fields.get('instruction'),
      agent_id: agent,
      max_cost_usd: fields.get('budget'),
      allowed_credential_ids: selected,
      kind,
      schedule:
        kind === 'schedule'
          ? { kind: timing, config, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone }
          : null,
    })
  }
  if (catalog.isError || roster.isError)
    return (
      <ApiErrorState
        error={catalog.error ?? roster.error}
        onRetry={() => {
          void catalog.refetch()
          void roster.refetch()
        }}
      />
    )
  const data = catalog.data
  if (!data || !roster.data) return <p role="status">{t('loading')}</p>
  const agents = roster.data.agents.filter(
    (a) => data.agents.includes(a.agent_id) && a.availability === 'available',
  )
  return (
    <div className="grid max-w-3xl gap-6">
      {agents.length ? (
        <form className="moldy-panel grid gap-3 p-4" onSubmit={submit}>
          <label>
            {t('agent')}
            <select
              required
              value={agent}
              onChange={(e) => {
                selectAgent(e.target.value)
                setSelected([])
              }}
            >
              <option value="">{t('choose')}</option>
              {agents.map((a) => (
                <option key={a.agent_id} value={a.agent_id}>
                  {a.display_name}
                </option>
              ))}
            </select>
          </label>
          <label>
            {t('name')}
            <Input required name="name" maxLength={100} />
          </label>
          <label>
            {t('instruction')}
            <Textarea required name="instruction" maxLength={8000} />
          </label>
          <label>
            {t('budget')}
            <Input required name="budget" type="number" min="0.00000001" step="0.00000001" />
          </label>
          <fieldset>
            <legend>{t('connections')}</legend>
            {connections.data?.length === 0 && <p>{t('noConnections')}</p>}
            {connections.data?.map((c) => (
              <label key={c.id} className="flex gap-2">
                <input
                  type="checkbox"
                  required={c.required}
                  aria-label={
                    (c.name ?? t('connectionId', { id: c.id.slice(0, 8) })) +
                    (c.required ? t('required') : '')
                  }
                  checked={selected.includes(c.id)}
                  onChange={(e) =>
                    setSelected(
                      e.target.checked ? [...selected, c.id] : selected.filter((id) => id !== c.id),
                    )
                  }
                />
                {c.name ?? t('connectionId', { id: c.id.slice(0, 8) })}
                {c.required && t('required')}
              </label>
            ))}
            {connections.isError && (
              <ApiErrorState error={connections.error} onRetry={() => void connections.refetch()} />
            )}
          </fieldset>
          <label>
            {t('kind')}
            <select
              value={kind}
              onChange={(e) => setKind(e.target.value === 'webhook' ? 'webhook' : 'schedule')}
            >
              <option value="schedule">{t('schedule')}</option>
              <option value="webhook">{t('webhook')}</option>
            </select>
          </label>
          {kind === 'schedule' && (
            <>
              <label>
                {t('repeat')}
                <select value={timing} onChange={(e) => setTiming(e.target.value)}>
                  {(['once', 'interval', 'cron'] as const).map((v) => (
                    <option key={v} value={v}>
                      {t(v)}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                {t(timing === 'once' ? 'at' : timing === 'interval' ? 'minutes' : 'expression')}
                <Input
                  key={timing}
                  required
                  name="timing"
                  type={
                    timing === 'once' ? 'datetime-local' : timing === 'interval' ? 'number' : 'text'
                  }
                  min={timing === 'interval' ? 5 : undefined}
                />
              </label>
            </>
          )}
          <Button type="submit" disabled={!agent || !connections.data || create.isPending}>
            {t('create')}
          </Button>
          {create.isError && <p role="alert">{t('createFailed')}</p>}
        </form>
      ) : (
        <p>{t('noAgents')}</p>
      )}
      {issued?.token && (
        <section className="moldy-panel grid gap-2 p-4">
          <h2>{t('hookSetup')}</h2>
          <code>{API_BASE + '/hooks/rooms/' + issued.automation.id}</code>
          <p>{t('hookHelp')}</p>
          <code className="break-all">{issued.token}</code>
          <Button onClick={() => setIssued(null)}>{t('dismiss')}</Button>
        </section>
      )}
      <section>
        <h2>{t('registered')}</h2>
        {!data.triggers.length && <p>{t('empty')}</p>}
        <ul>
          {data.triggers.map((a) => (
            <li className="flex items-center gap-3 py-2" key={a.id}>
              <span>
                {a.name ? a.name + ' · ' : ''} {t(a.kind)} · {t(a.status)}
              </span>
              {a.next_fire_at && (
                <time dateTime={a.next_fire_at}>{new Date(a.next_fire_at).toLocaleString()}</time>
              )}
              {a.status === 'active' && (
                <Button
                  variant="outline"
                  disabled={stop.isPending}
                  onClick={() => stop.mutate(a.id)}
                >
                  {t(a.kind === 'schedule' ? 'pause' : 'revoke')}
                </Button>
              )}
            </li>
          ))}
        </ul>
        {stop.isError && <p role="alert">{t('stopFailed')}</p>}
      </section>
      <section>
        <h2>{t('history')}</h2>
        {!data.recent.length && <p>{t('noRuns')}</p>}
        <ul>
          {data.recent.map((r) => (
            <li key={r.occurrence_id}>
              <Link
                className="underline"
                href={'/projects/' + roomId + '?thread=' + r.message_id + '&msg=' + r.message_id}
              >
                {[data.triggers.find((a) => a.id === r.automation_id)?.name, t('open')]
                  .filter(Boolean)
                  .join(' · ')}
              </Link>
            </li>
          ))}
        </ul>
      </section>
    </div>
  )
}
