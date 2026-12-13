'use client'

import { useAuiState, type ToolCallMessagePartProps } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import { CheckIcon } from 'lucide-react'

const stages = [1, 2, 3, 4, 5, 6, 7, 8] as const
type Item = { id: number; status: 'pending' | 'completed' | 'in_progress' }

function valid(item: unknown): item is Item {
  return (
    typeof item === 'object' &&
    item !== null &&
    'id' in item &&
    typeof item.id === 'number' &&
    'status' in item &&
    (item.status === 'completed' || item.status === 'in_progress' || item.status === 'pending')
  )
}

type Snapshot = {
  role?: string
  content?: readonly { type?: string; toolName?: string; args?: unknown }[]
}
function latestSnapshot(messages: readonly Snapshot[]): Item[] | undefined {
  for (let m = messages.length - 1; m >= 0; m--) {
    if (messages[m].role !== 'assistant') continue
    const parts = messages[m].content ?? []
    for (let n = parts.length - 1; n >= 0; n--) {
      const part = parts[n],
        args = part.args
      if (
        part.type !== 'tool-call' ||
        part.toolName !== 'phase_timeline' ||
        !args ||
        typeof args !== 'object' ||
        !('todos' in args)
      )
        continue
      const items: unknown = args.todos
      if (
        Array.isArray(items) &&
        items.length === stages.length &&
        items.every(valid) &&
        items.every((row, index) => row.id === stages[index]) &&
        items.filter((row) => row.status === 'in_progress').length <= 1
      )
        return items
    }
  }
}

export function BuilderTimeline({
  phase,
  completed = false,
}: {
  phase: number
  completed?: boolean
}) {
  const t = useTranslations('chat.phaseTimeline')
  const snapshot = useAuiState((s) => latestSnapshot(s.thread.messages))
  const reported: Item[] = completed
    ? stages.map((id) => ({ id, status: 'completed' }))
    : (snapshot ?? stages.map((id) => ({ id, status: id === phase ? 'in_progress' : 'pending' })))
  const next = reported.find((item) => item.status === 'pending')
  const items =
    next && snapshot && !reported.some((item) => item.status === 'in_progress')
      ? reported.map((item) => (item === next ? { ...item, status: 'in_progress' as const } : item))
      : reported
  const done = items.filter((item) => item.status === 'completed').length
  const active = items.find((item) => item.status === 'in_progress')
  const heading = active ? t(`names.${active.id}`) : t('title')
  return (
    <details
      data-builder-progress
      className="mx-auto max-h-56 w-full max-w-4xl shrink-0 overflow-auto border-b px-4 py-2 text-sm"
    >
      <summary className="cursor-pointer break-words font-semibold">
        <span aria-live="polite" aria-atomic="true">
          {heading}{' '}
          <span className="font-normal text-muted-foreground">
            {t('progress', { done, total: items.length })}
          </span>
        </span>
      </summary>
      <ol aria-label={t('title')} className="grid min-w-0 gap-x-6 pt-2 md:grid-cols-2">
        {items.map((item) => (
          <li
            className="flex min-w-0 items-center gap-2 py-1"
            key={item.id}
            aria-current={item.status === 'in_progress' ? 'step' : undefined}
          >
            {item.status === 'completed' ? (
              <CheckIcon className="size-4 shrink-0 text-primary-strong-text" aria-hidden />
            ) : (
              <span className="w-4 shrink-0 text-center tabular-nums">{item.id}</span>
            )}
            <span
              className={
                item.status === 'in_progress'
                  ? 'font-semibold text-primary-strong-text'
                  : 'text-foreground'
              }
            >
              {t(`names.${item.id}`)}
            </span>
            <span className="ml-auto shrink-0 text-xs text-muted-foreground">
              {t(`status.${item.status}`)}
            </span>
          </li>
        ))}
      </ol>
    </details>
  )
}

// The timeline stays registered so restored tool calls never fall back to raw arguments.
export function PhaseTimelineToolUI(
  _props: ToolCallMessagePartProps<{ todos?: unknown }, unknown>,
) {
  return null
}
