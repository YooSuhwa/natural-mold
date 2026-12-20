'use client'

import { useCallback, useLayoutEffect, useRef, useState, type RefObject } from 'react'
import { useTranslations } from 'next-intl'
import { useInfiniteQuery } from '@tanstack/react-query'
import { PlusIcon, XIcon } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { apiFetch } from '@/lib/api/client'
import {
  compose,
  relocate,
  type InlineTarget,
  type DraftChoices,
  type ComposerRefs,
} from '@/lib/ag-ui/composer-refs'
import { useMainBinding } from '@/lib/ag-ui/main-conversation'
import { requestSkillReview } from '@/lib/ag-ui/moldy-link-required'
import { ChoiceSheet, type PickerOptions } from './choice-sheet'
import { useMoldyFeatures } from './choice-catalog'
import { inCode } from '../commands/use-command-draft'
import { moldyQueryKeys } from '@/lib/query-keys/moldy'

import type { ResourceContextCandidate } from '@/lib/chat/context/resource-context'

type Entry = { start: number; end: number; trigger: '@' | '/' | '+'; query: string }
type History = { past: DraftChoices[]; current: DraftChoices; future: DraftChoices[] }
type Page = { items: (InlineTarget & { allowed_intents: string[] })[]; next_cursor: string | null }

export type Suggestions = {
  skills: ResourceContextCandidate[]
  agents: InlineTarget[]
  commands: InlineTarget[]
  select: (target: InlineTarget) => void
  category: string
}

export function detectChoice(text: string, end: number): Entry | null {
  const match = /(?:^|\s)([@/+])([^\s@/+]{0,120})$/.exec(text.slice(0, end))
  if (!match || inCode(text.slice(0, end))) return null
  const trigger = match[1]
  if (trigger !== '@' && trigger !== '/' && trigger !== '+') return null
  return { trigger, query: match[2], start: end - match[2].length - 1, end }
}

export function useInlineChoices({
  scope,
  text,
  input,
  write,
  onRefs,
  resources = 0,
  picker,
  shared = false,
  disabled = false,
  suppressTriggers = false,
}: {
  scope?: string
  text: string
  input: RefObject<HTMLTextAreaElement | null>
  write: (text: string) => void
  onRefs: (refs: ComposerRefs | undefined) => void
  resources?: number
  picker?: PickerOptions
  shared?: boolean
  disabled?: boolean
  suppressTriggers?: boolean
}) {
  const t = useTranslations('moldyHome')
  const [entry, setEntry] = useState<Entry | null>(null)
  const [query, setQuery] = useState<string | null>(null)
  const [index, setIndex] = useState(0)
  const [composing, setComposing] = useState(false)
  const history = useRef<History>({ past: [], future: [], current: { text, places: [] } })
  const [choices, setChoices] = useState<DraftChoices>({ text, places: [] })
  const [saved, setSaved] = useState<{
    scope: string
    text: string
    start: number
    end: number
    scroll: number
    returnTo?: HTMLButtonElement
    direction: 'forward' | 'backward' | 'none'
  }>()
  const sheet =
    scope && !disabled && saved?.scope === scope && saved.text === text ? saved : undefined
  const active = scope && !sheet && !disabled && !composing && !suppressTriggers ? entry : null
  const own = active && (!shared || active.trigger === '+')
  const refs = compose(choices.text, choices.places)
  const count = (refs?.bindings.length ?? 0) + resources
  useLayoutEffect(() => {
    if (!active) return
    const timer = window.setTimeout(() => setQuery(active.query), 130)
    return () => window.clearTimeout(timer)
  }, [active])
  const search = useInfiniteQuery({
    queryKey: moldyQueryKeys.inline(scope ?? '', active?.trigger ?? '', query ?? ''),
    enabled: !!active && query === active.query,
    retry: false,
    gcTime: 0,
    staleTime: 0,
    initialPageParam: null as string | null,
    queryFn: ({ signal, pageParam }) =>
      apiFetch<Page>('/api/moldy/candidates/search', {
        method: 'POST',
        signal,
        body: JSON.stringify({
          trigger: active?.trigger,
          query,
          kinds:
            active?.trigger === '@'
              ? ['agent', 'skill']
              : active?.trigger === '/'
                ? ['skill', 'tool', 'mcp_tool']
                : ['agent', 'room', 'skill', 'tool', 'mcp_tool'],
          ...(active?.trigger === '@'
            ? { intent_hint: 'view', conversation_id: shared ? scope : undefined }
            : {}),
          cursor: pageParam,
        }),
      }),
    getNextPageParam: (page) => page.next_cursor,
  })
  const highlighted = useRef<HTMLButtonElement>(null)
  useLayoutEffect(() => {
    if (own) highlighted.current?.scrollIntoView?.({ block: 'nearest' })
  }, [own, index, search.data])
  const busy = !!active && (query !== active.query || search.isPending || search.isRefetching)
  const remote =
    active && !busy && !search.isError
      ? (search.data?.pages.flatMap((page) =>
          page.items.filter((i) => i.allowed_intents.includes('view') && i.label.length <= 255),
        ) ?? [])
      : []
  const features = useMoldyFeatures(active?.query ?? '')
  const items = active?.trigger === '/' && !busy ? [...features, ...remote] : remote
  const selectionFrame = useRef<number | null>(null)
  const cancelSelection = useCallback(() => {
    if (selectionFrame.current !== null) cancelAnimationFrame(selectionFrame.current)
    selectionFrame.current = null
  }, [])
  useLayoutEffect(() => {
    const node = input.current
    if (!node || !scope || disabled) return
    const events = ['keydown', 'pointerdown', 'compositionstart', 'input']
    for (const event of events) node.addEventListener(event, cancelSelection, true)
    return () => {
      cancelSelection()
      for (const event of events) node.removeEventListener(event, cancelSelection, true)
    }
  }, [input, scope, disabled, cancelSelection])
  function scheduleSelection(restore: () => void) {
    cancelSelection()
    selectionFrame.current = window.requestAnimationFrame(() => {
      selectionFrame.current = null
      restore()
    })
  }
  function closeSheet() {
    setSaved(undefined)
    if (!sheet) return
    scheduleSelection(() => {
      const node = input.current
      if (node?.value !== sheet.text) return
      node.focus({ preventScroll: true })
      node.setSelectionRange(sheet.start, sheet.end, sheet.direction)
      node.scrollTop = sheet.scroll
      if (sheet.returnTo?.isConnected) sheet.returnTo.focus({ preventScroll: true })
    })
  }
  function apply(next: DraftChoices, caret: number, remember = true) {
    const state = history.current
    if (remember) {
      state.past = [...state.past.slice(-48), state.current]
      state.future = []
    }
    state.current = next
    setChoices(next)
    onRefs(compose(next.text, next.places))
    setEntry(null)
    write(next.text)
    scheduleSelection(() => {
      const node = input.current
      if (node?.value === next.text) {
        node.focus({ preventScroll: true })
        node.setSelectionRange(caret, caret)
        if (sheet) node.scrollTop = sheet.scroll
      }
    })
  }
  function select(target: InlineTarget) {
    const position = sheet ?? active
    if (!position || count >= 8 || history.current.current.places.length >= 127) return
    const { start, end } = position
    setSaved(undefined)
    const before = history.current.current
    if (active?.trigger === '@' && target.kind === 'skill') {
      const addReference = picker?.addReference
      if (!addReference) return
      addReference({ kind: 'skill', id: target.id, label: target.label })
      const text = before.text.slice(0, start) + before.text.slice(end)
      apply({ text, places: relocate(before, text) }, start)
      return
    }
    const display = (target.kind === 'agent' || target.kind === 'room' ? '@' : '/') + target.label
    const next = before.text.slice(0, start) + display + ' ' + before.text.slice(end)
    const places = before.places
      .filter((p) => p.start + p.display.length <= start || p.start >= end)
      .map((p) => (p.start < end ? p : { ...p, start: p.start + next.length - before.text.length }))
    apply(
      { text: next, places: [...places, { target, display, start }] },
      start + display.length + 1,
    )
  }
  function close() {
    setEntry(null)
    input.current?.focus()
    if (active) input.current?.setSelectionRange(active.end, active.end)
  }
  useLayoutEffect(() => {
    if (!scope) return
    const state = history.current
    if (state.current.text === text) return
    setSaved(undefined)
    const next = { text, places: relocate(state.current, text) }
    if (!text) {
      state.past = []
      state.future = []
    } else {
      if (state.current.places.length || next.places.length)
        state.past = [...state.past.slice(-48), state.current]
      state.future = []
    }
    state.current = next
    setChoices(next)
    onRefs(compose(text, next.places))
    const at = input.current?.selectionStart ?? text.length
    setEntry(detectChoice(text, at))
    setIndex(0)
  }, [scope, text, input, onRefs])
  useLayoutEffect(() => {
    const node = input.current
    if (!scope || !node || disabled || sheet) return
    const start = () => setComposing(true)
    const end = () => setComposing(false)
    const key = (event: KeyboardEvent) => {
      if (event.isComposing || event.keyCode === 229 || composing) return
      const state = history.current
      const caret = node.selectionStart
      if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'z') {
        const to = event.shiftKey ? state.past : state.future
        const from = event.shiftKey ? state.future : state.past
        const previous = from.pop()
        if (previous) {
          event.preventDefault()
          event.stopImmediatePropagation()
          to.push(state.current)
          apply(previous, previous.text.length, false)
        }
        return
      }
      if (
        node.selectionStart === node.selectionEnd &&
        (event.key === 'Backspace' || event.key === 'Delete')
      ) {
        const place = state.current.places.find((p) =>
          event.key === 'Backspace' ? p.start + p.display.length === caret : p.start === caret,
        )
        if (place) {
          event.preventDefault()
          event.stopImmediatePropagation()
          const next = text.slice(0, place.start) + text.slice(place.start + place.display.length)
          const places = state.current.places
            .filter((p) => p !== place)
            .map((p) =>
              p.start < place.start ? p : { ...p, start: p.start - place.display.length },
            )
          apply({ text: next, places }, place.start)
          return
        }
      }
      if (!own || event.shiftKey) return
      if (
        event.key === 'Enter' &&
        active.trigger === '/' &&
        !items.length &&
        !text.slice(0, active.start).trim()
      )
        return
      if (!['ArrowUp', 'ArrowDown', 'Enter', 'Escape'].includes(event.key)) return
      event.preventDefault()
      event.stopImmediatePropagation()
      if (event.key === 'Escape') close()
      else if (event.key === 'Enter') {
        if (items[index]) select(items[index])
        else if (!busy) close()
      } else if (items.length)
        setIndex((index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length)
    }
    const paste = (event: ClipboardEvent) => {
      const data = event.clipboardData
      if (!data || data.files?.length || !data.getData('text/plain')) return
      const state = history.current
      const start = node.selectionStart
      const end = node.selectionEnd
      if (start === end) return
      const places = state.current.places.filter(
        (p) => p.start + p.display.length <= start || p.start >= end,
      )
      if (places.length === state.current.places.length) return
      const next = { text: state.current.text, places }
      state.past = [...state.past.slice(-48), state.current]
      state.current = next
      state.future = []
      setChoices(next)
      setEntry(null)
      onRefs(compose(next.text, places))
    }
    node.addEventListener('paste', paste, true)
    node.addEventListener('keydown', key, true)
    node.addEventListener('compositionstart', start)
    node.addEventListener('compositionend', end)
    return () => {
      node.removeEventListener('paste', paste, true)
      node.removeEventListener('keydown', key, true)
      node.removeEventListener('compositionstart', start)
      node.removeEventListener('compositionend', end)
    }
  })
  const suggestions: Suggestions | undefined = scope
    ? {
        agents: items.filter((i) => i.kind === 'agent'),
        skills:
          active?.trigger === '@'
            ? items
                .filter((i) => i.kind === 'skill')
                .map((i) => ({
                  kind: 'skill' as const,
                  id: i.id,
                  label: i.label,
                  description: i.subtitle ?? undefined,
                }))
            : [],
        commands:
          active?.trigger !== '/'
            ? []
            : items.filter((i) => i.kind !== 'agent' && i.kind !== 'room'),
        category: t('kinds.agent'),
        select,
      }
    : undefined
  const binding = useMainBinding(scope ?? '')
  const pair = refs?.bindings.length === 2 && choices.text === text ? refs.bindings : []
  const recipient = pair.find((b) => b.kind === 'agent')
  const skill = pair.find((b) => b.kind === 'skill')
  const add = scope ? (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      disabled={disabled}
      className="min-h-11 min-w-11 gap-1 px-2 text-muted-foreground"
      aria-label={picker?.integrated ? t('add.label') : t('choose')}
      aria-haspopup="dialog"
      aria-expanded={!!sheet}
      onClick={(event) => {
        const node = input.current
        if (!node) return
        setEntry(null)
        setSaved({
          scope,
          text,
          start: node.selectionStart,
          end: node.selectionEnd,
          direction: node.selectionDirection,
          scroll: node.scrollTop,
          returnTo: picker?.integrated && event.detail === 0 ? event.currentTarget : undefined,
        })
      }}
    >
      <PlusIcon aria-hidden />
      {picker?.integrated ? (
        <span className="hidden @sm:inline">{t('add.label')}</span>
      ) : (
        t('choose')
      )}
    </Button>
  ) : null
  const panel = scope ? (
    <div className="flex min-w-0 flex-wrap items-center gap-1 empty:hidden">
      {!picker?.integrated && add}
      {sheet && (
        <ChoiceSheet
          key={sheet.scope}
          {...picker}
          scope={sheet.scope}
          count={count}
          onClose={closeSheet}
          onSelect={select}
        />
      )}
      {choices.places.map(({ target, display, start }) => (
        <Button
          type="button"
          disabled={disabled}
          key={start}
          variant="outline"
          size="sm"
          className="min-h-11 min-w-0 max-w-full gap-1.5"
          aria-label={t('removeChoice', { name: display })}
          onClick={() => {
            const next = text.slice(0, start) + text.slice(start + display.length)
            const places = choices.places
              .filter((p) => p.start !== start)
              .map((p) => (p.start < start ? p : { ...p, start: p.start - display.length }))
            apply({ text: next, places }, start)
          }}
        >
          {picker?.integrated && (
            <span className="shrink-0 text-xs text-muted-foreground">
              {t('kinds.' + target.kind)}
            </span>
          )}
          <span className="truncate">{display}</span>
          {target.kind !== 'feature' && target.id.slice(0, 6)}
          <XIcon aria-hidden />
        </Button>
      ))}
      {binding?.inlineChoices &&
        !binding.handoverRequired &&
        !binding.readOnlyAccess &&
        !binding.blockSubmission &&
        recipient &&
        skill && (
          <Button
            type="button"
            disabled={disabled || composing}
            variant="outline"
            size="sm"
            onClick={() =>
              requestSkillReview({
                main: binding.main,
                conversation: binding.executionId,
                recipient: { id: recipient.id, revision: recipient.revision },
                target: skill.id,
                revision: skill.revision,
              })
            }
          >
            {t('resourceLink.manage')}
          </Button>
        )}
      {own && (
        <div
          className="max-h-48 w-full overflow-y-auto rounded-lg border bg-card p-1"
          role="group"
          aria-label={t('choose')}
        >
          <Button type="button" size="sm" variant="ghost" onClick={close}>
            {t('closeChoices')}
          </Button>
          {count >= 8 ? (
            <p role="status">{t('choiceLimit')}</p>
          ) : busy ? (
            <p role="status">{t('choiceLoading')}</p>
          ) : search.isError ? (
            <p role="alert">{t('choiceError')}</p>
          ) : !items.length ? (
            <p role="status">{t('choiceEmpty')}</p>
          ) : (
            items.map((item, i) => (
              <Button
                ref={i === index ? highlighted : undefined}
                key={item.kind + item.id}
                variant={i === index ? 'secondary' : 'ghost'}
                type="button"
                aria-current={i === index}
                className="flex w-full min-w-0 justify-start"
                onClick={() => select(item)}
              >
                {t(`kinds.${item.kind}`)}
                <span className="truncate">{item.label}</span>
                {item.kind !== 'feature' && item.id.slice(0, 6)}
              </Button>
            ))
          )}
          {search.hasNextPage && (
            <Button
              type="button"
              variant="ghost"
              disabled={search.isFetchingNextPage}
              onClick={() => void search.fetchNextPage()}
            >
              {t('searchMore')}
            </Button>
          )}
        </div>
      )}
    </div>
  ) : null
  return { panel, suggestions, refs, count, add: picker?.integrated ? add : null }
}
