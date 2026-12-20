'use client'

import { MainChangesLocked, type MenuPanel } from './home-panels'
import { useContext, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import Link from 'next/link'
import { useTranslations, useLocale } from 'next-intl'
import { Button, buttonVariants } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectTrigger,
  SelectItem,
  SelectValue,
} from '@/components/ui/select'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from '@/components/ui/sheet'
import { ApiErrorState } from '@/components/shared/api-error-state'
import type { MainContext } from '@/lib/ag-ui/moldy-agent-input'
import { apiFetch } from '@/lib/api/client'
import { credentialsApi } from '@/lib/api/credentials'
import { useOAuthAuthorize, useOAuthCompletion } from '@/lib/hooks/use-oauth-completion'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import { moldyQueryKeys } from '@/lib/query-keys/moldy'

type Props = {
  panel?: MenuPanel
  main: MainContext
  execution: string
  orgId: string
  owner: string
  suggestion?: { request_id: string; recurrence: 'daily' | 'weekdays'; local_time: string }
  refresh?: () => Promise<unknown>
}
type Choice = { label: string; value: string }
type Plan = {
  calendar_ref: string
  credential_id: string
  local_time: string
  timezone: string
  recurrence: 'daily' | 'weekdays'
}
type Target = { trigger_id: string; revision: number }
type Briefing = Target & {
  active: boolean
  plan: Plan
  next_at: string | null
  summary: string | null
  last_status: string | null
  reason?: 'reconnect' | 'reconfirm' | 'unavailable' | 'late' | null
  result_ref: string | null
}
type Response = {
  briefings: Briefing[]
  calendars: { ref: string; label: string }[]
  confirmation_id: string | null
  account: string | null
  next_at: string | null
  following_at: string | null
}
type Card = {
  target?: Target
  plan: Plan
  confirmation: string
  request: string
  account: string
  calendar: string
  next: string
  following: string
}
function request(props: Props, operation: string, args: object = {}, signal?: AbortSignal) {
  return apiFetch<Response>('/api/moldy/briefings', {
    method: 'POST',
    body: JSON.stringify({
      conversation_id: props.execution,
      main: props.main,
      request_id:
        operation === 'preview' || operation === 'confirm' || operation === 'reject'
          ? (props.suggestion?.request_id ?? crypto.randomUUID())
          : crypto.randomUUID(),
      operation,
      ...args,
    }),
    signal,
  })
}
function SelectOne({
  label,
  value,
  items,
  onSelect,
}: {
  label: string
  value: string
  items: Choice[]
  onSelect: (value: string) => void
}) {
  return (
    <Select
      items={items}
      value={value || null}
      onValueChange={(item) => {
        if (item) onSelect(item)
      }}
    >
      <SelectTrigger aria-label={label} className="w-full min-w-0">
        <SelectValue placeholder={label} />
      </SelectTrigger>
      <SelectContent>
        {items.map((item) => (
          <SelectItem key={item.value} value={item.value}>
            {item.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}
export function BriefingSheet(props: Props) {
  const [open, setOpen] = useState(false)
  const t = useTranslations('moldyHome.briefings')
  return (
    <Sheet handle={props.panel?.handle} open={open} onOpenChange={setOpen}>
      {!props.panel && (
        <SheetTrigger render={<Button variant="outline" />}>
          {t(props.suggestion ? 'prepare' : 'title')}
        </SheetTrigger>
      )}
      <SheetContent
        finalFocus={props.panel?.focus}
        data-moldy-pilot="home"
        className="overflow-y-auto"
      >
        <SheetHeader>
          <SheetTitle>{t('title')}</SheetTitle>
          <SheetDescription>{t('help')}</SheetDescription>
        </SheetHeader>
        {open && <Panel {...props} />}
      </SheetContent>
    </Sheet>
  )
}
function Panel(props: Props) {
  const locked = useContext(MainChangesLocked)
  const nav = useTranslations('moldyHome.nav')
  const t = useTranslations('moldyHome.briefings')
  const locale = useLocale()
  const [target, setTarget] = useState<Target>()
  const [plan, setPlan] = useState<Plan>(() => ({
    credential_id: '',
    calendar_ref: '',
    recurrence: props.suggestion?.recurrence ?? 'weekdays',
    local_time: props.suggestion?.local_time ?? '09:00',
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Seoul',
  }))
  const [calendars, setCalendars] = useState<Choice[]>([])
  const [review, setReview] = useState<Card>()
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const { authorize, starting } = useOAuthAuthorize()
  const query = useQuery({
    queryKey: moldyQueryKeys.briefings(
      props.orgId,
      props.owner,
      props.execution,
      props.main.main_generation,
    ),
    queryFn: async ({ signal }) => {
      const response = await request(props, 'list', {}, signal)
      const accounts = (await credentialsApi.list()).filter(
        (row) =>
          row.user_id === props.owner &&
          row.definition_key === 'google_calendar_read_oauth2' &&
          !row.is_shared &&
          !row.is_system &&
          row.status !== 'disabled',
      )
      return { rows: response.briefings, accounts }
    },
    gcTime: 0,
    retry: false,
  })
  useOAuthCompletion({
    credentialId: plan.credential_id || null,
    enabled: !!plan.credential_id,
    onCompleted: () => {
      setReview(undefined)
      setCalendars([])
      void query.refetch()
    },
  })
  if (query.isError)
    return <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
  if (!query.data)
    return (
      <p role="status" className="p-4">
        {t('loading')}
      </p>
    )
  const { accounts, rows } = query.data
  const account = accounts.find((row) => row.id === plan.credential_id)
  const zone = (iso: string, tz: string) =>
    new Intl.DateTimeFormat(locale, {
      dateStyle: 'medium',
      timeStyle: 'short',
      timeZone: tz,
    }).format(new Date(iso))
  async function act(
    operation: 'calendars' | 'preview' | 'confirm' | 'pause' | 'reject',
    args: object,
  ) {
    if (busy || (locked && operation !== 'reject' && operation !== 'pause')) return
    const scope = currentOrgScope()
    setBusy(true)
    setFailed(false)
    try {
      const response = await request(props, operation, args)
      if (!isOrgScopeCurrent(scope)) return
      if (operation === 'calendars') {
        setCalendars(response.calendars.map((item) => ({ value: item.ref, label: item.label })))
        if (!response.calendars.length) setFailed(true)
      } else if (operation === 'preview') {
        const calendar = calendars.find((row) => row.value === plan.calendar_ref)
        if (
          response.confirmation_id &&
          response.account &&
          response.next_at &&
          response.following_at &&
          calendar
        ) {
          setReview({
            target,
            plan,
            confirmation: response.confirmation_id,
            request: props.suggestion?.request_id ?? crypto.randomUUID(),
            account: response.account,
            calendar: calendar.label,
            next: response.next_at,
            following: response.following_at,
          })
        } else setFailed(true)
      } else {
        await props.refresh?.()
        setReview(undefined)
        setTarget(undefined)
        setCalendars([])
        setPlan({ ...plan, credential_id: '', calendar_ref: '' })
        await query.refetch()
      }
    } catch {
      if (isOrgScopeCurrent(scope)) {
        setFailed(true)
        await query.refetch()
      }
    } finally {
      if (isOrgScopeCurrent(scope)) setBusy(false)
    }
  }
  return (
    <div className="flex min-w-0 flex-col gap-3 px-4 pb-4">
      {locked && <p role="status">{nav('locked')}</p>}
      {failed && <p role="alert">{t('failed')}</p>}
      {review ? (
        <div className="flex flex-col gap-3">
          <h3 className="font-semibold">{t('review')}</h3>
          <p className="break-words">
            {review.account} · {review.calendar}
          </p>
          <p>
            {t(review.plan.recurrence)} {review.plan.local_time} · {review.plan.timezone}
          </p>
          <p>{t('next', { time: zone(review.next, review.plan.timezone) })}</p>
          <p>{t('following', { time: zone(review.following, review.plan.timezone) })}</p>
          <p>{t('destination')}</p>
          <Button
            disabled={locked || busy}
            onClick={() =>
              void act('confirm', {
                confirmation_id: review.confirmation,
                request_id: review.request,
                plan: review.plan,
                ...review.target,
              })
            }
          >
            {t('confirm')}
          </Button>
          <Button
            variant="outline"
            disabled={busy}
            onClick={() => void act('reject', { confirmation_id: review.confirmation })}
          >
            {t('reject')}
          </Button>
        </div>
      ) : (
        <>
          {!props.suggestion &&
            rows.map((row) => (
              <section className="flex flex-col gap-2 border-b pb-3" key={row.trigger_id}>
                <h3 className="font-medium">
                  {t(row.plan.recurrence)} {row.plan.local_time} · {row.plan.timezone}
                </h3>
                <p>
                  {row.active && row.next_at
                    ? t('next', { time: zone(row.next_at, row.plan.timezone) })
                    : t('paused')}
                </p>
                {row.summary && <p>{row.summary}</p>}
                {!row.active && row.last_status === 'failed' && (
                  <p role="status">
                    {t(
                      row.reason === 'reconnect' || row.reason === 'reconfirm'
                        ? row.reason
                        : 'unavailable',
                    )}
                  </p>
                )}
                {row.reason === 'late' && <p>{t('late')}</p>}
                <div className="flex flex-wrap gap-2">
                  {row.active && (
                    <Button
                      variant="outline"
                      disabled={busy}
                      onClick={() =>
                        void act('pause', { trigger_id: row.trigger_id, revision: row.revision })
                      }
                    >
                      {t('pause')}
                    </Button>
                  )}
                  <Button
                    variant="outline"
                    disabled={locked || busy}
                    onClick={() => {
                      setTarget({ trigger_id: row.trigger_id, revision: row.revision })
                      setPlan({
                        ...row.plan,
                        credential_id: accounts.some(
                          (account) => account.id === row.plan.credential_id,
                        )
                          ? row.plan.credential_id
                          : '',
                        calendar_ref: '',
                      })
                      setCalendars([])
                    }}
                  >
                    {t(row.active ? 'edit' : 'resume')}
                  </Button>
                </div>
              </section>
            ))}
          <fieldset className="flex min-w-0 flex-col gap-3" disabled={locked || busy || starting}>
            <legend className="mb-2 font-semibold">{t(target ? 'edit' : 'create')}</legend>
            <Link
              data-slot="button"
              href="/settings/credentials"
              className={buttonVariants({ variant: 'outline' })}
            >
              {t('settings')}
            </Link>
            {accounts.length > 0 && (
              <SelectOne
                value={plan.credential_id}
                label={t('account')}
                items={accounts.map((row) => ({ value: row.id, label: row.name }))}
                onSelect={(id) => {
                  setCalendars([])
                  setPlan({ ...plan, credential_id: id, calendar_ref: '' })
                }}
              />
            )}
            {account && (
              <Button
                variant="outline"
                onClick={() => {
                  const scope = currentOrgScope()
                  void authorize(account.id, undefined, () => isOrgScopeCurrent(scope)).then(
                    (status) => {
                      if (isOrgScopeCurrent(scope)) setFailed(status !== 'started')
                    },
                  )
                }}
              >
                {t('authorize')}
              </Button>
            )}
            {account?.status === 'active' && (
              <Button
                variant="outline"
                onClick={() => void act('calendars', { credential_id: account.id })}
              >
                {t('fetch')}
              </Button>
            )}
            {!!calendars.length && (
              <>
                <SelectOne
                  label={t('calendar')}
                  items={calendars}
                  value={plan.calendar_ref}
                  onSelect={(value) => setPlan({ ...plan, calendar_ref: value })}
                />
                {props.suggestion ? (
                  <p>
                    {t(plan.recurrence)} {plan.local_time}
                  </p>
                ) : (
                  <>
                    <SelectOne
                      label={t('frequency')}
                      items={['weekdays', 'daily'].map((value) => ({
                        label: value === 'daily' ? t('daily') : t('weekdays'),
                        value,
                      }))}
                      value={plan.recurrence}
                      onSelect={(value) =>
                        setPlan({ ...plan, recurrence: value === 'daily' ? 'daily' : 'weekdays' })
                      }
                    />
                    <label>
                      {t('hour')}
                      <Input
                        type="time"
                        value={plan.local_time}
                        onChange={(e) => setPlan({ ...plan, local_time: e.target.value })}
                      />
                    </label>
                  </>
                )}
                <label>
                  {t('timezone')}
                  <Input
                    value={plan.timezone}
                    onChange={(e) => setPlan({ ...plan, timezone: e.target.value })}
                  />
                </label>
                <Button
                  disabled={
                    !plan.timezone ||
                    !plan.local_time ||
                    !calendars.some((item) => item.value === plan.calendar_ref)
                  }
                  onClick={() => void act('preview', { plan, ...target })}
                >
                  {t('review')}
                </Button>
              </>
            )}
            {target && (
              <Button variant="ghost" onClick={() => setTarget(undefined)}>
                {t('cancelEdit')}
              </Button>
            )}
          </fieldset>
        </>
      )}
    </div>
  )
}
