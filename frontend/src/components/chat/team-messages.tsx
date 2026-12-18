'use client'

import { useState } from 'react'
import { useSetAtom } from 'jotai'
import { chatRightRailAtom } from '@/lib/stores/chat-right-rail'
import type { ChildTask } from '@/lib/api/child-tasks'
import {
  type InfiniteData,
  useInfiniteQuery,
  useMutation,
  useQueryClient,
} from '@tanstack/react-query'
import { useFormatter, useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Sheet, SheetContent, SheetHeader, SheetTitle, SheetTrigger } from '@/components/ui/sheet'
import { Textarea } from '@/components/ui/textarea'
import { apiFetch } from '@/lib/api/client'
import { useSession } from '@/lib/auth/session'
import { redactSensitiveText as safe } from '@/lib/chat/sensitive-display'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import { conversationQueryKeys } from '@/lib/query-keys/conversations'

interface Entry {
  id: string
  team_id: string
  from_id: string
  to_id: string
  from_child_task_id?: string | null
  to_child_task_id?: string | null
  sender: string
  recipient: string
  text: string
  reason: string | null
  question_id: string | null
  pending: boolean
  required: boolean
  version: number
  expires_at: string
  status: string
  decision: string | null
  kind: string
}
interface Page {
  cursor?: string
  previous?: string | null
  events?: { message_id: string; previous: string; cursor: string }[]
  messages: Entry[]
  before: string | null
}
async function readPage(path: string, before: string | null, signal: AbortSignal, cached?: Page) {
  const params = new URLSearchParams()
  if (before) params.set('before', before)
  const read = () => apiFetch<Page>(path + (params.size ? '?' + params.toString() : ''), { signal })
  if (!cached?.cursor) return read()
  params.set('after', cached.cursor)
  const next = await read()
  if (!next.previous) return next

  let cursor = cached.cursor
  const contiguous =
    next.previous === cursor &&
    next.events?.length === next.messages.length &&
    next.events.every((event, index) => {
      if (event.previous !== cursor || event.message_id !== next.messages[index]?.id) return false
      cursor = event.cursor
      return true
    })
  if (!contiguous || cursor !== next.cursor) {
    // Rebuild from the authorized snapshot once. Hidden rows have no public sequence number.
    params.delete('after')
    return read()
  }
  return { ...next, messages: [...cached.messages, ...next.messages] }
}

type Action = 'answer' | 'skip' | 'stop'

function Decision({
  row,
  path,
  refresh,
}: {
  row: Entry
  path: string
  refresh: () => Promise<unknown>
}) {
  const t = useTranslations('chat.teamMessages')
  const format = useFormatter()
  const [text, setText] = useState('')
  const [stop, setStop] = useState(false)
  const scope = currentOrgScope()
  const submit = useMutation({
    mutationFn: async (action: Action) => {
      if (!isOrgScopeCurrent(scope)) throw new Error()
      await apiFetch(path + '/' + row.team_id + '/' + row.id + '/decision', {
        method: 'POST',
        body: JSON.stringify({
          action,
          text: action === 'answer' ? text : '',
          version: row.version,
        }),
      })
    },
    onSettled: async () => {
      if (isOrgScopeCurrent(scope)) await refresh()
    },
  })
  return (
    <div className="mt-2 space-y-2 rounded-lg bg-muted p-3">
      <p>{safe(row.reason ?? '')}</p>
      <p className="text-xs text-muted-foreground">
        {t('deadline', {
          time: format.dateTime(new Date(row.expires_at), {
            hour: 'numeric',
            minute: '2-digit',
            second: '2-digit',
          }),
        })}
      </p>
      <Textarea
        value={text}
        onChange={(e) => setText(e.target.value)}
        aria-label={t('answer')}
        placeholder={t('placeholder')}
        maxLength={4000}
        disabled={submit.isPending}
      />
      <p className="text-xs text-muted-foreground">
        {row.required ? t('required') : t('optional')}
      </p>
      <div className="flex flex-wrap gap-2">
        <Button
          size="sm"
          disabled={!text.trim() || submit.isPending}
          onClick={() => submit.mutate('answer')}
        >
          {t('answer')}
        </Button>
        {!row.required && (
          <Button
            size="sm"
            variant="outline"
            disabled={submit.isPending}
            onClick={() => submit.mutate('skip')}
          >
            {t('skip')}
          </Button>
        )}
        <Button
          size="sm"
          variant="ghost"
          disabled={submit.isPending}
          onClick={() => setStop(!stop)}
        >
          {stop ? t('back') : t('stop')}
        </Button>
      </div>
      {stop && (
        <div>
          <p>{t('confirm', { name: safe(row.sender) })}</p>
          <Button
            variant="destructive"
            size="sm"
            disabled={submit.isPending}
            onClick={() => submit.mutate('stop')}
          >
            {t('stop')}
          </Button>
        </div>
      )}
      {submit.isError && <p role="alert">{t('failed')}</p>}
    </div>
  )
}

export function TeamMessages({
  id,
  running,
  tasks = [],
}: {
  id: string
  running: boolean
  tasks?: readonly Pick<ChildTask, 'id' | 'tool_call_id'>[]
}) {
  const setRail = useSetAtom(chatRightRailAtom)
  const teamStrip = useTranslations('chat.teamStrip')
  const t = useTranslations('chat.teamMessages')
  const session = useSession()
  const owner = session.data?.id
  const scope = currentOrgScope()
  const [filter, setFilter] = useState('')
  const [open, setOpen] = useState(false)
  const path = '/api/conversations/' + id + '/team-messages'
  const client = useQueryClient()
  const queryKey = conversationQueryKeys.team(id, owner, scope.generation)
  const query = useInfiniteQuery({
    queryKey,
    enabled: !!owner && session.isSuccess,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => {
      const data = client.getQueryData<InfiniteData<Page, string | null>>(queryKey)
      const cached = data?.pages[data.pageParams.indexOf(pageParam)]
      return readPage(path, pageParam, signal, cached)
    },
    getNextPageParam: (page) => page.before ?? undefined,
    refetchInterval: (q) =>
      running || open || q.state.data?.pages.some((p) => p.messages.some((m) => m.pending))
        ? 3000
        : false,
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
    gcTime: 0,
    retry: false,
  })
  if (
    !owner ||
    !session.isSuccess ||
    !query.isFetchedAfterMount ||
    !query.isSuccess ||
    !isOrgScopeCurrent(scope)
  )
    return null
  const byId = new Map<string, Entry>()
  for (const page of query.data.pages) {
    for (const row of page.messages.toReversed()) {
      if ((byId.get(row.id)?.version ?? -1) < row.version) byId.set(row.id, row)
    }
  }
  const rows = [...byId.values()]
  if (!rows.length) return null
  const names = new Map<string, string>()
  for (const row of rows) {
    names.set(row.from_id, safe(row.sender))
    names.set(row.to_id, safe(row.recipient))
  }
  const pending = rows.filter((row) => row.pending)
  const needsReview = (row: Entry) =>
    !row.pending && ['hold', 'review', 'expired', 'canceled'].includes(row.status)
  const reviewCount = rows.filter(needsReview).length
  const selected = names.has(filter) ? filter : ''
  const visible = rows.filter(
    (row) => !selected || row.from_id === selected || row.to_id === selected,
  )
  const summaries = rows.slice(0, 3)
  const byTask = new Map(tasks.map((task) => [task.id, task]))
  const participant = (name: string, taskId?: string | null) => {
    const label = safe(name)
    const task = taskId && byTask.get(taskId)
    if (!task) return label
    return (
      <Button
        size="sm"
        variant="link"
        className="h-auto whitespace-normal p-0"
        aria-label={teamStrip('chipLabel', { name: label })}
        onClick={() => {
          if (!isOrgScopeCurrent(scope)) return
          setOpen(false)
          setFilter('')
          setRail({
            mode: 'subagent',
            subagent: {
              conversationId: id,
              childTaskId: task.id,
              toolCallId: task.tool_call_id,
              agentName: label,
            },
          })
        }}
      >
        {label}
      </Button>
    )
  }
  const jump = (key: string) => {
    document.getElementById('team-' + key)?.focus()
  }
  return (
    <Sheet
      open={open}
      onOpenChange={(next) => {
        setOpen(next)
        if (next) void query.refetch({ cancelRefetch: false })
        else setFilter('')
      }}
    >
      <SheetTrigger
        render={
          <Button
            variant="ghost"
            className="mx-auto h-auto w-full min-w-0 max-w-2xl flex-col items-start gap-1 px-4 py-2 text-left"
          />
        }
      >
        <span className="text-xs font-medium text-primary-strong-text">
          {pending.length ? t('pending', { count: pending.length }) : t('title')} ·{' '}
          {reviewCount > 0 && <>{t('reviewCount', { count: reviewCount })} · </>}
          {t('view', { count: rows.length })}
        </span>
        {summaries.map((row) => (
          <span className="block w-full truncate text-xs text-muted-foreground" key={row.id}>
            {safe(row.sender)} → {safe(row.recipient)} · {safe(row.text)}
          </span>
        ))}
      </SheetTrigger>
      <SheetContent className="data-[side=right]:w-full data-[side=right]:sm:max-w-lg">
        <SheetHeader>
          <SheetTitle>{t('title')}</SheetTitle>
        </SheetHeader>
        <div className="flex flex-wrap gap-1 px-4">
          {[['', t('all')], ...names.entries()].map(([key, name]) => (
            <Button
              key={key}
              size="sm"
              variant={selected === key ? 'secondary' : 'ghost'}
              className="max-w-full"
              aria-pressed={selected === key}
              onClick={() => setFilter(key)}
            >
              <span className="truncate">{name}</span>
            </Button>
          ))}
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-6">
          {visible
            .filter((row) => row.pending || needsReview(row))
            .map((row) => (
              <Button
                key={row.id}
                size="sm"
                variant="link"
                className="block max-w-full truncate"
                onClick={() => jump(row.id)}
              >
                {row.pending ? (
                  t('pendingName', { name: safe(row.sender) })
                ) : (
                  <>
                    {safe(row.sender)} · {t('status.' + row.status)}
                  </>
                )}
              </Button>
            ))}
          {visible.map((row) => (
            <article
              tabIndex={-1}
              id={'team-' + row.id}
              key={row.id}
              className="space-y-1 break-all border-b border-border py-3 focus-visible:ring-2 focus-visible:ring-ring"
            >
              <p className="text-sm font-medium">
                {participant(row.sender, row.from_child_task_id)} →{' '}
                {participant(row.recipient, row.to_child_task_id)}
              </p>
              <p className="text-xs text-muted-foreground">
                {t('kind.' + row.kind)} · {row.pending ? t('waiting') : t('status.' + row.status)}
              </p>
              <p className="whitespace-pre-wrap">{safe(row.text)}</p>
              {row.question_id && (
                <Button size="sm" variant="link" onClick={() => jump(row.question_id ?? '')}>
                  {t('original')}
                </Button>
              )}
              {row.pending && (
                <Decision key={row.version} path={path} row={row} refresh={query.refetch} />
              )}
            </article>
          ))}
          {query.hasNextPage && (
            <Button
              variant="ghost"
              disabled={query.isFetching}
              onClick={() => void query.fetchNextPage()}
            >
              {t('older')}
            </Button>
          )}
        </div>
      </SheetContent>
    </Sheet>
  )
}
