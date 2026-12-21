'use client'

import type { MenuPanel } from './home-panels'
import { HomeSheetContent } from './home-sheet'
import { useRef, useState } from 'react'
import { useFormatter, useTranslations } from 'next-intl'
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import { BriefcaseBusinessIcon } from 'lucide-react'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { conversationAccessDenied } from '@/lib/chat-runs/conversation-access'
import {
  conversationGateFailureFromError,
  type ConversationGateNotice,
} from '@/lib/chat-runs/conversation-gate-error'
import {
  Sheet,
  SheetHeader,
  SheetTitle,
  SheetDescription,
  SheetTrigger,
} from '@/components/ui/sheet'
import { Skeleton } from '@/components/ui/skeleton'
import { apiFetch, ApiError } from '@/lib/api/client'
import { independentJobsApi } from '@/lib/api/independent-chat-jobs'
import type { MainContext } from '@/lib/ag-ui/moldy-agent-input'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import { notificationQueryKeys } from '@/lib/query-keys/notifications'
import { moldyQueryKeys } from '@/lib/query-keys/moldy'
import type { IndependentChatJob } from '@/lib/types/independent-chat-job'

type Work = {
  work_id: string
  task_title: string | null
  created_at: string
  revision: number
  state: IndependentChatJob['status']
  reason_code?: 'timeout' | 'quota_exceeded' | 'unavailable' | null
  waiting_for: 'serial' | 'capacity' | null
  steps: { original_run_id: string; step_id: string; independent_job_id: string | null }[]
  allowed_actions: string[]
  read_at: string | null
  summary_state: 'waiting' | 'running' | 'completed' | 'failed' | null
}
type Page = { items: Work[]; next_cursor: string | null }
type Props = {
  panel?: MenuPanel
  owner: string
  orgId: string
  main: MainContext
  execution: string
  allowUpdate?: boolean
  unread?: number
  source: string | null
  proposalKey?: string
  refresh: () => Promise<unknown>
}

export function WorkSheet(props: Props) {
  const t = useTranslations('moldyHome')
  const [open, setOpen] = useState(false)
  const [checking, setChecking] = useState(false)
  return (
    <Sheet
      handle={props.panel?.handle}
      open={open}
      onOpenChange={(next) => {
        setOpen(next)
        if (next) {
          setChecking(true)
          void props.refresh().finally(() => setChecking(false))
        }
      }}
    >
      {props.panel ? (
        props.unread ? (
          <SheetTrigger render={<Button variant="soft" className="shrink-0" />}>
            {t('nav.unread', { count: props.unread })}
          </SheetTrigger>
        ) : null
      ) : (
        <SheetTrigger render={<Button variant="outline" />}>
          <BriefcaseBusinessIcon aria-hidden />
          {t('work')}
          {!!props.unread && <span>{t('unreadResults', { count: props.unread })}</span>}
        </SheetTrigger>
      )}
      <HomeSheetContent
        finalFocus={props.panel && !props.unread ? props.panel.focus : undefined}
        className="overflow-y-auto"
      >
        <SheetHeader>
          <SheetTitle>{t('work')}</SheetTitle>
          <SheetDescription>{t('workHelp')}</SheetDescription>
        </SheetHeader>
        {open && <WorkList {...props} checking={checking} />}
      </HomeSheetContent>
    </Sheet>
  )
}

function WorkList({
  owner,
  orgId,
  main,
  execution,
  source,
  proposalKey,
  allowUpdate,
  refresh,
  checking,
}: Props & { checking: boolean }) {
  const t = useTranslations('moldyHome')
  const jobs = useTranslations('chat.independentJobs')
  const format = useFormatter()
  const [failure, setFailure] = useState<unknown>()
  const [busy, setBusy] = useState(false)
  const [started, setStarted] = useState<string>()
  const pending = useRef(new Map<string, string>())
  const submitting = useRef(false)
  const cache = useQueryClient()
  const work = useInfiniteQuery({
    queryKey: moldyQueryKeys.work(orgId, owner, execution, main.context_revision),
    initialPageParam: null as string | null,
    queryFn: ({ signal, pageParam }) =>
      apiFetch<Page>(
        '/api/moldy/work' + (pageParam ? '?' + new URLSearchParams({ cursor: pageParam }) : ''),
        { signal: AbortSignal.any([signal, AbortSignal.timeout(30000)]) },
      ),
    getNextPageParam: (page) => page.next_cursor,
    retry: false,
    gcTime: 0,
    refetchInterval: (query) =>
      query.state.data?.pages.some((p) =>
        p.items.some(
          (item) =>
            ['queued', 'running', 'canceling'].includes(item.state) ||
            item.summary_state === 'waiting' ||
            item.summary_state === 'running',
        ),
      )
        ? 3000
        : false,
  })
  const rows = work.data?.pages.flatMap((page) => page.items)
  const accepted =
    started === source ||
    rows?.some((row) => row.steps.some((step) => step.original_run_id === source))
  async function submit(row?: Work, action: 'cancel' | 'mark_read' = 'cancel') {
    if (submitting.current || checking || (!row && !source)) return
    const scope = currentOrgScope()
    const op = row ? row.work_id + ':' + row.revision + ':' + action : source
    if (!op) return
    const id = row ? (pending.current.get(op) ?? crypto.randomUUID()) : (proposalKey ?? op)
    pending.current.set(op, id)
    submitting.current = true
    setBusy(true)
    setFailure(undefined)
    try {
      await apiFetch<Work>(
        row ? '/api/moldy/work/' + encodeURIComponent(row.work_id) + '/actions' : '/api/moldy/work',
        {
          method: 'POST',
          signal: AbortSignal.timeout(30000),
          body: JSON.stringify(
            row
              ? {
                  main,
                  action_id: id,
                  step_id: row.steps[0].step_id,
                  expected_revision: row.revision,
                  action,
                }
              : {
                  main,
                  conversation_id: execution,
                  request_id: id,
                  operation: 'task.start',
                  typed_args: { instruction_ref: source, format: 'text' },
                },
          ),
        },
      )
      if (!isOrgScopeCurrent(scope)) return
      if (!row) setStarted(op)
      if (!row && proposalKey) await refresh()
      if (action === 'mark_read') {
        void cache.invalidateQueries({ queryKey: notificationQueryKeys.org(orgId) })
        await refresh()
      }
      await work.refetch()
    } catch (error) {
      if (!isOrgScopeCurrent(scope)) return
      setFailure(error)
      if (error instanceof ApiError && (error.status === 409 || error.status === 404))
        await refresh()
      await work.refetch()
    } finally {
      submitting.current = false
      setBusy(false)
    }
  }
  if (work.isError) return <ApiErrorState error={work.error} onRetry={() => void work.refetch()} />
  if (!rows) return <Skeleton className="h-24 w-full" />
  return (
    <div className="space-y-4 px-4 pb-6">
      {source ? (
        <Button disabled={busy || checking || accepted} onClick={() => void submit()}>
          {accepted ? t('accepted') : t('startWork')}
        </Button>
      ) : rows.length === 0 ? (
        <p className="text-body text-muted-foreground">{t('workUnavailable')}</p>
      ) : null}
      {failure != null && <ApiErrorState error={failure} onRetry={() => void work.refetch()} />}
      {rows.length === 0 && <p role="status">{t('emptyWork')}</p>}
      {rows.map((row) => (
        <article
          className="min-w-0 space-y-2 rounded-lg border p-3"
          key={row.work_id}
          aria-labelledby={`work-title-${row.work_id}`}
          aria-describedby={row.created_at ? `work-time-${row.work_id}` : undefined}
        >
          <h3 id={`work-title-${row.work_id}`} className="break-words text-sm font-semibold">
            {row.task_title?.trim() || t('untitledWork')}
          </h3>
          <div className="flex flex-wrap items-center gap-2 text-sm">
            {row.created_at && (
              <time
                id={`work-time-${row.work_id}`}
                className="text-muted-foreground"
                dateTime={row.created_at}
              >
                {format.dateTime(new Date(row.created_at), {
                  dateStyle: 'medium',
                  timeStyle: 'medium',
                  timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
                })}
              </time>
            )}
            <strong>
              {row.reason_code ? t('workReason.' + row.reason_code) : jobs('status.' + row.state)}
            </strong>
            {row.allowed_actions.includes('cancel') && (
              <Button
                size="sm"
                variant="outline"
                disabled={busy || checking}
                onClick={() => void submit(row)}
              >
                {jobs('stopJob')}
              </Button>
            )}
          </div>
          {row.summary_state && (
            <p role="status" className="text-sm text-muted-foreground">
              {t('resultSummary.' + row.summary_state)}
            </p>
          )}
          {row.read_at ? (
            <p className="text-sm text-muted-foreground">{t('resultRead')}</p>
          ) : (
            row.allowed_actions.includes('mark_read') && (
              <Button
                variant="outline"
                size="sm"
                disabled={busy || checking}
                onClick={() => void submit(row, 'mark_read')}
              >
                {t('readResult')}
              </Button>
            )
          )}
          {allowUpdate && row.allowed_actions.includes('update') && (
            <WorkUpdate
              row={row}
              main={main}
              disabled={checking || busy}
              refresh={async () => {
                await Promise.all([refresh(), work.refetch()])
              }}
            />
          )}
          {row.waiting_for && (
            <p role="status" className="text-body text-muted-foreground">
              {t(row.waiting_for === 'serial' ? 'serialWait' : 'capacityWait')}
            </p>
          )}
          {row.steps[0].independent_job_id && (
            <WorkProgress
              execution={execution}
              orgId={orgId}
              owner={owner}
              jobId={row.steps[0].independent_job_id}
              state={row.state}
            />
          )}
        </article>
      ))}
      {work.hasNextPage && (
        <Button
          variant="outline"
          disabled={work.isFetchingNextPage}
          onClick={() => void work.fetchNextPage()}
        >
          {t('moreWork')}
        </Button>
      )}
    </div>
  )
}

function WorkProgress({
  owner,
  orgId,
  execution,
  jobId,
  state,
}: Pick<Props, 'owner' | 'orgId' | 'execution'> & { jobId: string; state: string }) {
  const t = useTranslations('chat.independentJobs')
  const [open, setOpen] = useState(false)
  const query = useQuery({
    queryKey: moldyQueryKeys.progress(orgId, owner, execution, jobId, state),
    queryFn: ({ signal }) =>
      independentJobsApi.progress(
        execution,
        jobId,
        AbortSignal.any([signal, AbortSignal.timeout(30000)]),
      ),
    enabled: open,
    retry: false,
    gcTime: 0,
  })
  return (
    <>
      <Button variant="ghost" size="sm" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? t('hideProgress') : t('showProgress')}
      </Button>
      {open &&
        (query.isError ? (
          <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
        ) : query.data ? (
          <div className="whitespace-pre-wrap break-words">
            <p>{query.data.answer || query.data.steps.join(' · ') || t('noSteps')}</p>
          </div>
        ) : (
          <Skeleton className="h-12 w-full" />
        ))}
    </>
  )
}

function WorkUpdate({
  row,
  main,
  disabled,
  refresh,
}: {
  row: Work
  main: MainContext
  disabled: boolean
  refresh: () => Promise<void>
}) {
  const t = useTranslations('moldyHome')
  const gate = useTranslations('chat.page.recovery')
  const [draft, setDraft] = useState('')
  const [notice, setNotice] = useState<
    'updateReceived' | 'updateChanged' | 'updateDenied' | 'updateUnconfirmed'
  >()
  const [failure, setFailure] = useState<ConversationGateNotice>()
  const [pending, setPending] = useState(false)
  const request = useRef<
    { action_id: string; expected_revision: number; step_id: string } | undefined
  >(undefined)
  const sending = useRef(false)
  const blocked =
    notice === 'updateChanged' ||
    notice === 'updateDenied' ||
    (failure && failure !== 'gate_unavailable')
  async function send() {
    if (sending.current || blocked || disabled || !draft.trim()) return
    const scope = currentOrgScope()
    const target = request.current ?? {
      action_id: crypto.randomUUID(),
      expected_revision: row.revision,
      step_id: row.steps[0].step_id,
    }
    request.current = target
    sending.current = true
    setPending(true)
    setFailure(undefined)
    setNotice(undefined)
    try {
      const receipt = await apiFetch<Work & { receipt_id?: string }>(
        '/api/moldy/work/' + encodeURIComponent(row.work_id) + '/actions',
        {
          method: 'POST',
          signal: AbortSignal.timeout(30000),
          body: JSON.stringify({ ...target, main, action: 'update', change_text: draft.trim() }),
        },
      )
      if (!isOrgScopeCurrent(scope)) return
      if (
        !receipt.receipt_id ||
        receipt.work_id !== row.work_id ||
        receipt.revision <= target.expected_revision
      ) {
        setNotice('updateUnconfirmed')
        return
      }
      request.current = undefined
      setDraft('')
      setNotice('updateReceived')
    } catch (error) {
      if (!isOrgScopeCurrent(scope)) return
      const rejection = conversationGateFailureFromError(error)
      if (conversationAccessDenied(error)) {
        request.current = undefined
        setDraft('')
        setNotice('updateDenied')
      } else if (rejection) setFailure(rejection.notice)
      else if (error instanceof ApiError && [409, 422].includes(error.status))
        setNotice('updateChanged')
      else setNotice('updateUnconfirmed')
    } finally {
      if (isOrgScopeCurrent(scope)) await refresh()
      sending.current = false
      setPending(false)
    }
  }
  return (
    <div className="space-y-2">
      <Textarea
        aria-label={t('updateWork')}
        placeholder={t('updateWork')}
        maxLength={12000}
        disabled={pending || notice === 'updateDenied'}
        value={draft}
        onChange={(event) => {
          request.current = undefined
          setDraft(event.target.value)
          setNotice(undefined)
          setFailure(undefined)
        }}
      />
      <Button
        size="sm"
        disabled={disabled || pending || !!blocked || !draft.trim()}
        onClick={() => void send()}
      >
        {t('sendUpdate')}
      </Button>
      {(notice || failure) && (
        <p role="status" className="text-body text-muted-foreground">
          {failure ? gate(failure) : notice ? t(notice) : null}
        </p>
      )}
    </div>
  )
}
