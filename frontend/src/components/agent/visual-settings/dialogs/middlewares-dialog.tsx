'use client'

import { useMemo, useState } from 'react'
import { LayersIcon, PlusIcon, SearchIcon, Trash2Icon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { DialogShell } from '@/components/shared/dialog-shell'
import { ErrorState } from '@/components/shared/error-state'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { Skeleton } from '@/components/ui/skeleton'
import { middlewareTypesMissingFromCatalog } from '@/lib/agents/middleware-catalog'
import { useMiddlewares } from '@/lib/hooks/use-middlewares'
import type { MiddlewareRegistryItem } from '@/lib/types'

/**
 * 통합 미들웨어 추가 다이얼로그.
 *
 * SubAgents/ToolsSkills 다이얼로그와 같은 2-column (Current | Available) 패턴.
 * visual-settings의 MiddlewaresNode와 form-mode의 MiddlewaresBox 양쪽에서 사용.
 *
 * 카테고리 필터(chip)는 우측 컬럼 위에 노출.
 */

type CategoryFilter = 'all' | 'context' | 'planning' | 'safety' | 'reliability' | 'provider'

const CATEGORY_FILTERS: CategoryFilter[] = [
  'all',
  'context',
  'planning',
  'safety',
  'reliability',
  'provider',
]

interface MiddlewaresDialogProps {
  open: boolean
  onOpenChange: (v: boolean) => void
  selectedTypes: Set<string>
  onToggleMiddleware: (type: string) => void
  /**
   * 미리 로드된 카탈로그를 외부에서 주입할 수 있음 (visual-settings는 부모가 들고 있음).
   * 미제공 시 useMiddlewares()로 직접 조회.
   */
  allMiddlewares?: MiddlewareRegistryItem[]
}

export function MiddlewaresDialog({
  open,
  onOpenChange,
  selectedTypes,
  onToggleMiddleware,
  allMiddlewares: providedAll,
}: MiddlewaresDialogProps) {
  const t = useTranslations('agent.visualSettings.addMiddlewaresDialog')
  const { data: fetched, isError, refetch } = useMiddlewares()
  const allMiddlewares = useMemo(() => providedAll ?? fetched ?? [], [providedAll, fetched])
  const isLoading = !providedAll && !fetched
  // No catalog because its request failed: the skeletons would wait for nothing.
  const loadFailed = isLoading && isError

  const [query, setQuery] = useState('')
  const [category, setCategory] = useState<CategoryFilter>('all')

  const selected = useMemo(
    () => allMiddlewares.filter((m) => selectedTypes.has(m.type)),
    [allMiddlewares, selectedTypes],
  )
  // Not allMiddlewares: it is [] while the catalog loads, which would list every saved type.
  const missing = useMemo(
    () => middlewareTypesMissingFromCatalog(selectedTypes, providedAll ?? fetched),
    [selectedTypes, providedAll, fetched],
  )
  const available = useMemo(() => {
    const q = query.trim().toLowerCase()
    return allMiddlewares
      .filter((m) => !selectedTypes.has(m.type) && !m.superseded_by && !m.disabled_reason)
      .filter((m) => (category === 'all' ? true : m.category === category))
      .filter((m) =>
        !q
          ? true
          : m.display_name.toLowerCase().includes(q) ||
            m.description.toLowerCase().includes(q) ||
            m.type.toLowerCase().includes(q),
      )
  }, [allMiddlewares, selectedTypes, category, query])

  return (
    <DialogShell open={open} onOpenChange={onOpenChange} size="xl" height="tall">
      <DialogShell.Header
        icon={<LayersIcon className="size-5" />}
        title={t('title')}
        description={t('description')}
      />
      <DialogShell.Body>
        {loadFailed ? (
          <ErrorState title={t('loadFailed')} onRetry={() => void refetch()} />
        ) : (
          <div className="grid gap-6 md:grid-cols-2">
            <CurrentColumn
              isLoading={isLoading}
              selected={selected}
              missing={missing}
              onRemove={onToggleMiddleware}
              t={t}
            />
            <AvailableColumn
              isLoading={isLoading}
              available={available}
              query={query}
              onQueryChange={setQuery}
              category={category}
              onCategoryChange={setCategory}
              onAdd={onToggleMiddleware}
              tc={t}
            />
          </div>
        )}
      </DialogShell.Body>
    </DialogShell>
  )
}

function CurrentColumn({
  isLoading,
  selected,
  missing,
  onRemove,
  t,
}: {
  isLoading: boolean
  selected: MiddlewareRegistryItem[]
  missing: string[]
  onRemove: (type: string) => void
  t: ReturnType<typeof useTranslations>
}) {
  const count = selected.length + missing.length
  return (
    <section className="flex min-h-0 flex-col">
      <h3 className="mb-3 text-sm font-medium">{t('current', { count })}</h3>
      <div className="max-h-[60vh] space-y-2 overflow-y-auto pr-1 sm:h-[60vh]">
        {isLoading ? (
          <Skeleton className="h-20 w-full" />
        ) : count === 0 ? (
          <EmptyBox>{t('selectedEmpty')}</EmptyBox>
        ) : (
          <>
            {selected.map((m) => (
              <SelectedCard key={m.type} item={m} onRemove={() => onRemove(m.type)} />
            ))}
            {missing.map((type) => (
              <MissingCard key={type} type={type} onRemove={() => onRemove(type)} />
            ))}
          </>
        )}
      </div>
    </section>
  )
}

function AvailableColumn({
  isLoading,
  available,
  query,
  onQueryChange,
  category,
  onCategoryChange,
  onAdd,
  tc,
}: {
  isLoading: boolean
  available: MiddlewareRegistryItem[]
  query: string
  onQueryChange: (v: string) => void
  category: CategoryFilter
  onCategoryChange: (v: CategoryFilter) => void
  onAdd: (type: string) => void
  tc: ReturnType<typeof useTranslations>
}) {
  return (
    <section className="flex min-h-0 flex-col">
      <h3 className="mb-3 text-sm font-medium">{tc('available')}</h3>
      <div className="relative mb-3">
        <SearchIcon className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
        <Input
          value={query}
          onChange={(e) => onQueryChange(e.target.value)}
          placeholder={tc('searchPlaceholder')}
          className="pl-9 focus-visible:border-input focus-visible:ring-0"
        />
      </div>
      <div className="mb-3 flex flex-wrap gap-1">
        {CATEGORY_FILTERS.map((cat) => (
          <button
            key={cat}
            type="button"
            onClick={() => onCategoryChange(cat)}
            className={`rounded-full px-2.5 py-0.5 moldy-ui-caption font-medium transition-colors ${
              category === cat
                ? 'bg-primary text-primary-foreground'
                : 'bg-muted text-muted-foreground hover:bg-muted/80'
            }`}
          >
            {cat === 'all' ? tc('categories.all') : cat}
          </button>
        ))}
      </div>
      <div className="max-h-[60vh] space-y-2 overflow-y-auto pr-1 sm:h-[60vh]">
        {isLoading ? (
          <Skeleton className="h-20 w-full" />
        ) : available.length === 0 ? (
          <EmptyBox>{query.trim().length > 0 ? tc('noResults') : tc('empty')}</EmptyBox>
        ) : (
          available.map((m) => (
            <AvailableCard key={m.type} item={m} addLabel={tc('add')} onAdd={() => onAdd(m.type)} />
          ))
        )}
      </div>
    </section>
  )
}

function SelectedCard({ item, onRemove }: { item: MiddlewareRegistryItem; onRemove: () => void }) {
  const t = useTranslations('agent.visualSettings.addMiddlewaresDialog')
  return (
    <MiddlewareCard
      item={item}
      align="center"
      subtitle={
        <>
          <p className="truncate font-mono moldy-ui-caption text-muted-foreground">{item.type}</p>
          {item.disabled_reason ? (
            <p className="moldy-ui-caption text-muted-foreground">
              {t.has(`disabledReason.${item.disabled_reason}`)
                ? t(`disabledReason.${item.disabled_reason}`)
                : t('disabled')}
            </p>
          ) : item.superseded_by ? (
            <p className="moldy-ui-caption text-muted-foreground">{t('superseded')}</p>
          ) : null}
        </>
      }
      categoryBadgeVariant="secondary"
      action={<RemoveButton name={item.display_name} onRemove={onRemove} />}
    />
  )
}

/** A saved type the catalog does not list, shown by its type so it can be removed. */
function MissingCard({ type, onRemove }: { type: string; onRemove: () => void }) {
  const t = useTranslations('agent.visualSettings.addMiddlewaresDialog')
  return (
    <div className="flex items-center gap-3 rounded-lg border p-3">
      <span className="moldy-dashboard-action-icon moldy-status-warn flex size-8 shrink-0 items-center justify-center rounded-md">
        <LayersIcon className="size-4" />
      </span>
      <div className="min-w-0 flex-1">
        <p className="truncate font-mono text-sm font-medium">{type}</p>
        <p className="moldy-ui-caption text-muted-foreground">{t('missing')}</p>
      </div>
      <RemoveButton name={type} onRemove={onRemove} />
    </div>
  )
}

function RemoveButton({ name, onRemove }: { name: string; onRemove: () => void }) {
  const t = useTranslations('agent.visualSettings.addMiddlewaresDialog')
  return (
    <Button
      size="sm"
      variant="ghost"
      onClick={onRemove}
      className="shrink-0"
      aria-label={t('removeNamed', { name })}
    >
      <Trash2Icon className="size-3.5" />
      {t('remove')}
    </Button>
  )
}

function AvailableCard({
  item,
  addLabel,
  onAdd,
}: {
  item: MiddlewareRegistryItem
  addLabel: string
  onAdd: () => void
}) {
  const t = useTranslations('agent.visualSettings.addMiddlewaresDialog')
  return (
    <MiddlewareCard
      item={item}
      align="start"
      subtitle={
        <p className="line-clamp-2 moldy-ui-caption text-muted-foreground">{item.description}</p>
      }
      categoryBadgeVariant="outline"
      extraBadge={
        item.provider_specific ? (
          <Badge variant="secondary" className="shrink-0 moldy-ui-micro">
            {item.provider_specific}
          </Badge>
        ) : null
      }
      action={
        <Button
          size="sm"
          variant="outline"
          onClick={onAdd}
          className="shrink-0"
          aria-label={t('addNamed', { name: item.display_name })}
        >
          <PlusIcon className="size-3.5" />
          {addLabel}
        </Button>
      }
    />
  )
}

function MiddlewareCard({
  item,
  align,
  subtitle,
  categoryBadgeVariant,
  extraBadge,
  action,
}: {
  item: MiddlewareRegistryItem
  align: 'start' | 'center'
  subtitle: React.ReactNode
  categoryBadgeVariant: 'secondary' | 'outline'
  extraBadge?: React.ReactNode
  action: React.ReactNode
}) {
  return (
    <div
      className={`flex gap-3 rounded-lg border p-3 ${
        align === 'center' ? 'items-center' : 'items-start'
      }`}
    >
      <span className="moldy-dashboard-action-icon moldy-status-warn flex size-8 shrink-0 items-center justify-center rounded-md">
        <LayersIcon className="size-4" />
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <p className="truncate text-sm font-medium">{item.display_name}</p>
          <Badge variant={categoryBadgeVariant} className="shrink-0 moldy-ui-micro">
            {item.category}
          </Badge>
          {extraBadge}
        </div>
        {subtitle}
      </div>
      {action}
    </div>
  )
}

function EmptyBox({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex h-32 items-center justify-center rounded-lg border border-dashed text-center text-sm text-muted-foreground">
      {children}
    </div>
  )
}
