import { useEffect, useState } from 'react'
import { useInfiniteQuery } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { catalogEntry, type InlineTarget } from '@/lib/ag-ui/composer-refs'
import { apiFetch } from '@/lib/api/client'
import { moldyQueryKeys } from '@/lib/query-keys/moldy'
import {
  resourceContextReferenceKey,
  resourceContextReferenceSchema,
  type ResourceContextCandidate,
  type ResourceContextReference,
} from '@/lib/chat/context/resource-context'

const remote = ['agent', 'skill', 'tool', 'mcp_tool', 'conversation', 'room'] as const
export const filters = [
  'all',
  'agent',
  'capabilities',
  'materials',
  'feature',
  'skill',
  'tool',
  'mcp_tool',
  'conversation',
  'files',
  'room',
  'links',
] as const
export type Filter = (typeof filters)[number]
type RowBase = { label: string; detail?: string | null; fingerprint: string }
type Row = RowBase &
  (
    | { type: 'target'; target: InlineTarget }
    | { type: 'reference'; reference: ResourceContextReference }
    | { type: 'link'; kind: 'mcp_tool' | 'skill'; id: string; revision: string }
  )
type Page = { items: unknown[]; next_cursor: string | null }

function matches(query: string, ...parts: (string | undefined | null)[]) {
  const normalize = (s: string) => s.normalize('NFKC').replace(/\s+/gu, '').toLowerCase()
  return normalize(parts.join(' ')).includes(normalize(query))
}

export function useMoldyFeatures(query: string): InlineTarget[] {
  const t = useTranslations('moldyHome.picker')
  const choices: InlineTarget[] = [
    {
      kind: 'feature',
      id: 'agent.draft',
      revision: '1',
      label: t('create'),
      subtitle: t('createHint'),
    },
    { kind: 'feature', id: 'task.start', revision: '1', label: t('work'), subtitle: t('workHint') },
  ]
  return choices.filter((p) => matches(query, p.label, p.subtitle))
}

export function useChoiceCatalog(
  scope: string,
  conversation: string | undefined,
  filter: Filter,
  query: string,
  composing: boolean,
  candidates: readonly ResourceContextCandidate[],
) {
  const [delayed, setDelayed] = useState('')
  const features = useMoldyFeatures(query)
  const kinds =
    filter === 'links'
      ? ['skill', 'mcp_tool']
      : remote.filter(
          (k) =>
            filter === 'all' ||
            k === filter ||
            (filter === 'capabilities' && (k === 'skill' || k === 'tool' || k === 'mcp_tool')) ||
            (filter === 'materials' && k === 'conversation'),
        )
  const deferred = delayed !== query || composing
  useEffect(() => {
    if (composing) return
    const timer = window.setTimeout(() => setDelayed(query), 150)
    return () => window.clearTimeout(timer)
  }, [query, composing])
  const search = useInfiniteQuery({
    queryKey: moldyQueryKeys.picker(scope, conversation, filter, delayed),
    enabled: !!kinds.length && !deferred,
    retry: false,
    gcTime: 0,
    staleTime: 0,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      apiFetch<Page>('/api/moldy/candidates/search', {
        method: 'POST',
        signal,
        body: JSON.stringify({
          trigger: '+',
          query: delayed,
          kinds,
          intent_hint: 'view',
          conversation_id: conversation,
          cursor: pageParam,
        }),
      }),
    getNextPageParam: (page) => page.next_cursor,
  })
  const busy =
    composing || (kinds.length > 0 && (deferred || search.isPending || search.isRefetching))
  const error = kinds.length > 0 && !deferred && search.isError
  const rows = new Map<string, Row>()
  function add(row: Row) {
    if (!rows.has(row.fingerprint)) rows.set(row.fingerprint, row)
  }
  if (!busy && !error && kinds.length) {
    for (const item of search.data?.pages.flatMap((page) => page.items) ?? []) {
      const parsed = catalogEntry.safeParse(item)
      if (!parsed.success || !kinds.some((kind) => kind === parsed.data.kind)) continue
      const { id, label, kind, subtitle, revision, allowed_intents } = parsed.data
      const common = { label, detail: subtitle, fingerprint: kind + ':' + id }
      if (filter === 'links') {
        if ((kind === 'skill' || kind === 'mcp_tool') && allowed_intents.includes('review_link'))
          add({ ...common, type: 'link', kind, id, revision })
      } else if (kind === 'conversation') {
        add({ ...common, type: 'reference', reference: { kind, id, label } })
      } else {
        add({ ...common, type: 'target', target: { id, label, kind, revision, subtitle } })
      }
    }
  }
  if (!composing && (filter === 'all' || filter === 'feature')) {
    for (const target of features)
      add({
        type: 'target',
        label: target.label,
        detail: target.subtitle,
        fingerprint: target.id,
        target,
      })
  }
  if (!composing && (filter === 'all' || filter === 'files' || filter === 'materials')) {
    for (const item of candidates) {
      if (item.kind !== 'file' && item.kind !== 'artifact') continue
      const { description, ...reference } = item
      if (!matches(query, item.label, description)) continue
      const parsed = resourceContextReferenceSchema.safeParse(reference)
      if (parsed.success)
        add({
          type: 'reference',
          reference: parsed.data,
          label: item.label ?? item.id,
          detail: description,
          fingerprint: resourceContextReferenceKey(item),
        })
    }
  }
  return { rows: Array.from(rows.values()), busy, error, search }
}
