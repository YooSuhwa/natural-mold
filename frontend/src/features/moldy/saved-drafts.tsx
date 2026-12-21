'use client'

import { useState } from 'react'
import { useFormatter, useTranslations } from 'next-intl'
import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { Sheet, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet'
import { Skeleton } from '@/components/ui/skeleton'
import { apiFetch } from '@/lib/api/client'
import { moldyQueryKeys } from '@/lib/query-keys/moldy'
import type { MenuPanel } from './home-panels'
import { HomeSheetContent } from './home-sheet'

type Scope = { owner: string; orgId: string; generation: number }
type Item = { id: string; created_at: string }
type Page = { items: Item[]; next_cursor: string | null }
const path = '/api/moldy/drafts'

export function SavedDrafts({ panel, ...scope }: Scope & { panel: MenuPanel }) {
  const [open, setOpen] = useState(false)
  const t = useTranslations('moldyHome.nav')
  return (
    <Sheet handle={panel.handle} open={open} onOpenChange={setOpen}>
      <HomeSheetContent className="overflow-y-auto" finalFocus={panel.focus}>
        <SheetHeader>
          <SheetTitle>{t('drafts')}</SheetTitle>
          <SheetDescription>{t('help')}</SheetDescription>
        </SheetHeader>
        {open && <List {...scope} />}
      </HomeSheetContent>
    </Sheet>
  )
}

function Retry({ retry }: { retry: () => void }) {
  const t = useTranslations('moldyHome.nav')
  return (
    <div className="grid gap-2" role="alert">
      <p>{t('unavailable')}</p>
      <Button variant="outline" onClick={retry}>
        {t('retry')}
      </Button>
    </div>
  )
}

function List(scope: Scope) {
  const t = useTranslations('moldyHome.nav')
  const format = useFormatter()
  const [selected, select] = useState<string>()
  const list = useInfiniteQuery({
    queryKey: moldyQueryKeys.drafts(scope.orgId, scope.owner, scope.generation),
    initialPageParam: null as string | null,
    queryFn: ({ signal, pageParam }) =>
      apiFetch<Page>(pageParam ? path + '?cursor=' + encodeURIComponent(pageParam) : path, {
        signal,
      }),
    getNextPageParam: (page) => page.next_cursor,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: 'always',
    refetchOnMount: 'always',
  })
  const items = list.data?.pages.flatMap((page) => page.items) ?? []
  return (
    <div className="flex min-w-0 flex-col gap-3 px-4 pb-4">
      {list.isError ? (
        <Retry retry={() => void list.refetch()} />
      ) : list.isPending || list.isRefetching ? (
        <Skeleton className="h-16 w-full" />
      ) : !items.length ? (
        <p role="status">{t('empty')}</p>
      ) : (
        <>
          <ul className="divide-y">
            {items.map((item) => (
              <li key={item.id} className="grid min-w-0 gap-2 py-2">
                <Button
                  variant="ghost"
                  className="h-auto justify-start whitespace-normal text-left"
                  aria-expanded={selected === item.id}
                  onClick={() => select((current) => (current === item.id ? undefined : item.id))}
                >
                  {t('copy', {
                    time: format.dateTime(new Date(item.created_at), {
                      dateStyle: 'medium',
                      timeStyle: 'medium',
                      timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
                    }),
                    id: item.id.slice(0, 8),
                  })}
                </Button>
                {selected === item.id && <Copy {...scope} id={item.id} />}
              </li>
            ))}
          </ul>
          {list.hasNextPage && (
            <Button
              variant="outline"
              disabled={list.isFetching}
              onClick={() => void list.fetchNextPage()}
            >
              {t('loadMore')}
            </Button>
          )}
        </>
      )}
    </div>
  )
}

function Copy({ owner, orgId, generation, id }: Scope & { id: string }) {
  const row = useQuery({
    queryKey: moldyQueryKeys.draft(orgId, owner, generation, id),
    queryFn: ({ signal }) =>
      apiFetch<Item & { text: string }>(path + '/' + encodeURIComponent(id), { signal }),
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: 'always',
    refetchOnMount: 'always',
  })
  if (row.isError || (row.data && row.data.id !== id))
    return <Retry retry={() => void row.refetch()} />
  if (!row.data || !row.isFetchedAfterMount || row.isFetching)
    return <Skeleton className="h-16 w-full" />
  return <p className="moldy-muted-panel p-3 whitespace-pre-wrap wrap-anywhere">{row.data.text}</p>
}
