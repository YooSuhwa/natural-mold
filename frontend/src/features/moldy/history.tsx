'use client'

import { useState } from 'react'
import { useTranslations, useFormatter } from 'next-intl'
import { useInfiniteQuery } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { ApiError, apiFetch } from '@/lib/api/client'
import { moldyQueryKeys } from '@/lib/query-keys/moldy'
import type { MainContext } from '@/lib/ag-ui/moldy-agent-input'

type HistoryItem = {
  role: 'assistant' | 'user'
  seq: number
  at: string | null
  text: string
  ref: string
  partial: boolean
}
type Page = { items: HistoryItem[]; cursor: string | null }

type Props = {
  owner: string
  orgId: string
  conversation: string
  main: MainContext
}

export function HistoryPanel({ owner, orgId, conversation, main }: Props) {
  const t = useTranslations('moldyHome.history')
  const format = useFormatter()
  const [text, setText] = useState('')
  const [query, setQuery] = useState('')
  const [timeline, setTimeline] = useState(false)
  const [anchor, setAnchor] = useState('')
  const scope = JSON.stringify([conversation, main, timeline])
  const enabled = timeline || Boolean(query && query === text.trim())
  const result = useInfiniteQuery({
    queryKey: moldyQueryKeys.history(orgId, owner, scope, query, anchor),
    queryFn: ({ pageParam, signal }) =>
      apiFetch<Page>('/api/moldy/history', {
        method: 'POST',
        signal,
        body: JSON.stringify({
          conversation_id: conversation,
          main,
          kind: anchor ? 'history_range' : timeline ? 'timeline' : 'history',
          query: anchor || query,
          focus: anchor && !timeline ? query : undefined,
          cursor: pageParam,
        }),
      }),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.cursor,
    enabled,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: 'always',
  })
  const rows = result.data?.pages.flatMap((page) => page.items) ?? []
  return (
    <div className="grid min-w-0 gap-3 px-4 pb-4">
      <form
        className="flex gap-2"
        onSubmit={(event) => {
          event.preventDefault()
          if (!text.trim()) return
          if (enabled && !anchor) void result.refetch()
          setAnchor('')
          setTimeline(false)
          setQuery(text.trim())
        }}
      >
        <Input
          value={text}
          onChange={(event) => {
            setTimeline(false)
            setText(event.target.value)
            setAnchor('')
            setQuery('')
          }}
          aria-label={t('label')}
          placeholder={t('hint')}
          maxLength={120}
        />
        <Button type="submit" disabled={!text.trim()}>
          {t('submit')}
        </Button>
      </form>
      {!anchor && (
        <Button
          variant="outline"
          onClick={() => {
            if (timeline) void result.refetch()
            setTimeline(true)
            setText('')
            setQuery('')
          }}
        >
          {t('timeline')}
        </Button>
      )}
      {anchor && (
        <Button variant="outline" onClick={() => setAnchor('')}>
          {t('back')}
        </Button>
      )}
      {enabled &&
        (result.isError && result.error instanceof ApiError && result.error.status === 404 ? (
          <p role="alert" className="text-sm text-muted-foreground">
            {t('unavailable')}
          </p>
        ) : result.isError ? (
          <ApiErrorState error={result.error} onRetry={() => void result.refetch()} />
        ) : result.isPending || result.isRefetching ? (
          <Skeleton className="h-16 w-full" />
        ) : !rows.length ? (
          <p role="status">{t('empty')}</p>
        ) : (
          <ol className="divide-y">
            {rows.map((item) => (
              <li
                key={item.ref}
                className="grid min-w-0 gap-2 py-3"
                aria-current={anchor === item.ref ? true : undefined}
              >
                <div className="text-sm text-muted-foreground">
                  {t(item.role)} · {t('order', { number: item.seq + 1 })}
                  {item.at && (
                    <>
                      {' '}
                      ·{' '}
                      <time dateTime={item.at}>
                        {format.dateTime(new Date(item.at), {
                          dateStyle: 'medium',
                          timeStyle: 'short',
                        })}
                      </time>
                    </>
                  )}
                </div>
                <p className="whitespace-pre-wrap break-all">
                  {item.text}
                  {item.partial ? '…' : ''}
                </p>
                {!anchor && (
                  <Button variant="outline" onClick={() => setAnchor(item.ref)}>
                    {t('nearby')}
                  </Button>
                )}
              </li>
            ))}
          </ol>
        ))}
      {enabled && result.hasNextPage && !result.isError && (
        <Button
          variant="outline"
          disabled={result.isFetching}
          onClick={() => void result.fetchNextPage()}
        >
          {t('more')}
        </Button>
      )}
    </div>
  )
}
