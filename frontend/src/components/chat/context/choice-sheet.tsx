'use client'

import { useId, useLayoutEffect, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { PaperclipIcon, XIcon } from 'lucide-react'
import { Sheet, SheetContent, SheetTitle, SheetDescription } from '@/components/ui/sheet'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ResourceLink } from '@/features/moldy/resource-link'
import type { InlineTarget } from '@/lib/ag-ui/composer-refs'
import type { MainContext } from '@/lib/ag-ui/moldy-agent-input'
import type {
  ResourceContextCandidate,
  ResourceContextReference,
} from '@/lib/chat/context/resource-context'
import { filters, useChoiceCatalog, type Filter } from './choice-catalog'
import styles from './choice-sheet.module.css'

export type PickerOptions = {
  conversation?: string
  main?: MainContext
  integrated?: boolean
  readOnly?: boolean
  attach?: () => void
  candidates?: readonly ResourceContextCandidate[]
  addReference?: (value: ResourceContextReference) => void
  resourcesLoading?: boolean
  resourcesError?: boolean
}
type Props = PickerOptions & {
  scope: string
  onClose: () => void
  onSelect: (item: InlineTarget) => void
  count: number
}

export function ChoiceSheet({
  scope,
  conversation,
  main,
  attach,
  integrated,
  readOnly,
  candidates,
  addReference,
  resourcesLoading,
  resourcesError,
  onClose,
  onSelect,
  count,
}: Props) {
  const t = useTranslations('moldyHome')
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<Filter>('all')
  const [index, setIndex] = useState(0)
  const [composing, setComposing] = useState(false)
  const [reviewKey, setReviewKey] = useState<string>()
  const input = useRef<HTMLInputElement>(null)
  const sheet = useRef<HTMLDivElement>(null)
  const active = useRef<HTMLButtonElement>(null)
  const list = useId()
  const { rows, busy, error, search } = useChoiceCatalog(
    scope,
    conversation,
    filter,
    query,
    composing,
    candidates ?? [],
  )
  const atLimit = count >= 8
  const current = rows.length ? Math.min(index, rows.length - 1) : 0
  const selected = rows[current]
  const review = rows.find((row) => row.fingerprint === reviewKey)
  const includesFiles = filter === 'files' || filter === 'materials'
  const loading = busy || (includesFiles && resourcesLoading)
  const failed = error || (includesFiles && resourcesError)
  const links = Boolean(main && conversation)
  const categories = filters.filter((f) => {
    if (integrated) {
      if (['skill', 'tool', 'mcp_tool', 'conversation', 'files'].includes(f)) return false
      if (f === 'materials') return !!addReference
    } else if (f === 'capabilities' || f === 'materials') return false
    if (f === 'files') return !!candidates
    if (f === 'links') return links && !readOnly
    return f !== 'conversation' || !!addReference
  })
  useLayoutEffect(() => {
    const viewport = window.visualViewport
    const node = sheet.current
    if (!node || !viewport) return
    const resize = () => {
      const covered = Math.max(0, window.innerHeight - viewport.height - viewport.offsetTop)
      const compact = viewport.height < 560
      if (node.hasAttribute('data-compact') !== compact) {
        node.toggleAttribute('data-compact', compact)
        if (compact)
          node.querySelector('[aria-pressed="true"]')?.scrollIntoView?.({
            inline: 'nearest',
            block: 'nearest',
          })
      }
      node.style.setProperty('--composer-visible-height', viewport.height + 'px')
      node.style.setProperty('--composer-keyboard-height', covered + 'px')
      active.current?.scrollIntoView?.({ block: 'nearest' })
    }
    resize()
    viewport.addEventListener('resize', resize)
    viewport.addEventListener('scroll', resize)
    return () => {
      viewport.removeEventListener('resize', resize)
      viewport.removeEventListener('scroll', resize)
    }
  }, [])
  useLayoutEffect(() => {
    active.current?.scrollIntoView?.({ block: 'nearest' })
  }, [current, filter, rows.length])
  function choose(row: typeof selected) {
    if (!row || loading || composing) return
    if (row.type === 'link') {
      setReviewKey(row.fingerprint)
      return
    }
    if (atLimit) return
    if (row.type === 'target') onSelect(row.target)
    else if (addReference) {
      addReference(row.reference)
      onClose()
    }
  }
  function reset() {
    setReviewKey(undefined)
    setIndex(0)
  }
  return (
    <Sheet
      open
      onOpenChange={(open) => {
        if (!open && !composing) onClose()
      }}
    >
      <SheetContent
        side="bottom"
        ref={sheet}
        showCloseButton={false}
        data-integrated={integrated || undefined}
        initialFocus={input}
        finalFocus={false}
        className={
          styles.panel + ' mx-auto w-full max-w-2xl gap-2 overflow-y-auto rounded-t-lg px-3 pt-2'
        }
      >
        <div className="flex items-center gap-2">
          <SheetTitle className="min-w-0 flex-1 text-base">
            {t(integrated ? 'add.title' : 'choose')}
          </SheetTitle>
          <SheetDescription className="sr-only">{t('picker.help')}</SheetDescription>
          {(attach || integrated) && (
            <Button
              type="button"
              onClick={() => {
                onClose()
                attach?.()
              }}
              disabled={!attach}
              className="min-h-11"
              variant="outline"
              size="sm"
            >
              <PaperclipIcon aria-hidden />
              {t('picker.attach')}
            </Button>
          )}
          <Button
            type="button"
            size="icon"
            variant="ghost"
            className="size-11"
            aria-label={t('closeChoices')}
            onClick={onClose}
          >
            <XIcon aria-hidden />
          </Button>
        </div>
        <Input
          className="min-h-11"
          type="search"
          ref={input}
          autoComplete="off"
          role="combobox"
          aria-autocomplete="list"
          aria-haspopup="listbox"
          aria-expanded
          aria-controls={list}
          aria-activedescendant={selected && !loading ? list + '-' + current : undefined}
          aria-label={t('picker.search')}
          placeholder={t('picker.search')}
          maxLength={120}
          value={query}
          onCompositionStart={() => setComposing(true)}
          onCompositionEnd={() => setComposing(false)}
          onChange={(event) => {
            setQuery(event.target.value)
            reset()
          }}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing || composing || event.keyCode === 229) {
              event.stopPropagation()
              return
            }
            if (!['ArrowDown', 'ArrowUp', 'Enter', 'Escape'].includes(event.key)) return
            event.preventDefault()
            event.stopPropagation()
            if (event.key === 'Escape') onClose()
            else if (event.key === 'Enter') choose(selected)
            else if (rows.length && !loading)
              setIndex((current + (event.key === 'ArrowDown' ? 1 : -1) + rows.length) % rows.length)
          }}
        />
        {integrated && (
          <p className="text-caption">
            {t(readOnly ? 'add.blocked' : !attach ? 'add.idle' : 'add.help')}
          </p>
        )}
        <div
          role="group"
          aria-label={t('picker.categories')}
          className="flex shrink-0 gap-1 overflow-x-auto pb-1"
        >
          {categories.map((key) => (
            <Button
              type="button"
              key={key}
              variant={filter === key ? 'secondary' : 'ghost'}
              size="sm"
              aria-pressed={filter === key}
              className="min-h-11 shrink-0"
              onClick={(e) => {
                setFilter(key)
                reset()
                e.currentTarget.scrollIntoView?.({ inline: 'nearest', block: 'nearest' })
                input.current?.focus({ preventScroll: true })
              }}
            >
              {integrated && (key === 'agent' || key === 'capabilities' || key === 'materials')
                ? t('add.' + key)
                : key === 'all' || key === 'links' || key === 'files'
                  ? t('picker.' + key)
                  : t('kinds.' + key)}
            </Button>
          ))}
        </div>
        <p className="text-xs text-muted-foreground" role="status" aria-live="polite" aria-atomic>
          {integrated && (
            <span className="mr-2 font-medium tabular-nums">{t('add.atLimit', { count })}</span>
          )}
          {loading
            ? t('choiceLoading')
            : atLimit && filter !== 'links'
              ? t('choiceLimit')
              : rows.length
                ? t('picker.count', { count: rows.length })
                : !failed
                  ? t('choiceEmpty')
                  : null}
        </p>
        {failed && <p role="alert">{t('choiceError')}</p>}
        <div className={styles.results + ' min-w-0 overflow-y-auto'}>
          <div id={list} role="listbox" aria-label={t('picker.results')} aria-busy={!!loading}>
            {!loading &&
              rows.map((row, i) => {
                const target =
                  row.type === 'reference'
                    ? row.reference
                    : row.type === 'target'
                      ? row.target
                      : row
                const identifier = target.kind === 'feature' ? '' : target.id.slice(0, 6)
                return (
                  <button
                    key={row.fingerprint}
                    type="button"
                    ref={i === current ? active : undefined}
                    id={list + '-' + i}
                    tabIndex={-1}
                    role="option"
                    aria-selected={current === i}
                    disabled={atLimit && row.type !== 'link'}
                    className="flex min-h-11 w-full min-w-0 items-center justify-between gap-2 rounded-md p-2 text-start hover:bg-accent aria-selected:bg-accent disabled:opacity-60"
                    onClick={() => {
                      setIndex(i)
                      choose(row)
                    }}
                  >
                    <span className="flex min-w-0 flex-col">
                      <span className="text-xs text-muted-foreground">
                        {t('kinds.' + target.kind)}
                      </span>
                      <span className="truncate font-medium">{row.label}</span>
                      {row.detail && (
                        <span className="truncate text-xs text-muted-foreground">{row.detail}</span>
                      )}
                    </span>
                    <span className="shrink-0 text-end text-xs text-muted-foreground">
                      <span className="block">
                        {row.type === 'link'
                          ? t('picker.review')
                          : row.type === 'reference'
                            ? t('picker.reference')
                            : t('picker.available')}
                      </span>
                      {identifier}
                    </span>
                  </button>
                )
              })}
          </div>
          {search.hasNextPage && !loading && (
            <Button
              type="button"
              variant="outline"
              className="w-full"
              disabled={search.isFetchingNextPage}
              onClick={() => void search.fetchNextPage()}
            >
              {t('searchMore')}
            </Button>
          )}
        </div>
        {review?.type === 'link' && main && conversation && !loading && (
          <ResourceLink
            key={JSON.stringify([main, conversation, review.fingerprint, review.revision])}
            main={main}
            conversation={conversation}
            kind={review.kind}
            target={review.id}
            revision={review.revision}
            refresh={() => {
              void search.refetch()
            }}
          />
        )}
      </SheetContent>
    </Sheet>
  )
}
