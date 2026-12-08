'use client'

import type { CSSProperties } from 'react'
import { useAuiState, type ToolCallMessagePartProps } from '@assistant-ui/react'
import { CheckIcon, SparklesIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { BuilderHeaderIcon, BuilderMuted, BuilderTitle } from './builder-primitives'

type PhaseStatus = 'pending' | 'in_progress' | 'completed'

interface PhaseTodo {
  id: number
  name: string
  status: PhaseStatus
}

interface TimelineArgs {
  todos?: unknown
}

const PHASE_TIMELINE_TOOL_NAME = 'phase_timeline'

function selectLatestPhaseTimelineId(
  messages: readonly {
    role?: string
    content?: readonly { type?: string; toolName?: string; toolCallId?: string }[]
  }[],
): string | undefined {
  let latest: string | undefined
  for (const m of messages) {
    if (m.role !== 'assistant') continue
    for (const part of m.content ?? []) {
      if (
        part.type === 'tool-call' &&
        part.toolName === PHASE_TIMELINE_TOOL_NAME &&
        part.toolCallId
      ) {
        latest = part.toolCallId
      }
    }
  }
  return latest
}

function deriveInProgress(todos: PhaseTodo[]): PhaseTodo[] {
  if (todos.some((t) => t.status === 'in_progress')) return todos
  const idx = todos.findIndex((t) => t.status === 'pending')
  if (idx < 0) return todos
  const next = [...todos]
  next[idx] = { ...next[idx], status: 'in_progress' }
  return next
}

function isPhaseTodo(value: unknown): value is PhaseTodo {
  return (
    typeof value === 'object' &&
    value !== null &&
    'id' in value &&
    typeof value.id === 'number' &&
    'name' in value &&
    typeof value.name === 'string' &&
    'status' in value &&
    (value.status === 'completed' || value.status === 'pending' || value.status === 'in_progress')
  )
}

function PhaseDot({ status }: { status: PhaseStatus }) {
  if (status === 'completed') {
    return (
      <span className="moldy-phase-dot" data-status={status}>
        <CheckIcon className="size-3" strokeWidth={3} />
      </span>
    )
  }
  if (status === 'in_progress') {
    return (
      <span className="moldy-phase-dot" data-status={status}>
        <span className="moldy-phase-dot-core" data-status={status} />
      </span>
    )
  }
  return (
    <span className="moldy-phase-dot" data-status={status}>
      <span className="moldy-phase-dot-core" data-status={status} />
    </span>
  )
}

function StatusBadge({ status }: { status: PhaseStatus }) {
  const t = useTranslations('chat.phaseTimeline')

  return (
    <span className="moldy-phase-status" data-status={status}>
      {status === 'in_progress' && <span className="moldy-phase-status-pulse" />}
      {t(`status.${status}`)}
    </span>
  )
}

function ProgressRail({ todos }: { todos: PhaseTodo[] }) {
  const t = useTranslations('chat.phaseTimeline')
  const items = deriveInProgress(todos ?? [])
  const total = items.length || 1
  const done = items.filter((t) => t.status === 'completed').length
  const ratio = Math.min(100, (done / total) * 100)
  const phaseStyle = { '--phase-ratio': `${ratio}%` } as CSSProperties

  return (
    <div className="moldy-phase-rail" style={phaseStyle}>
      <div className="mb-3.5 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <BuilderHeaderIcon>
            <SparklesIcon className="size-3" />
          </BuilderHeaderIcon>
          <BuilderTitle>{t('title')}</BuilderTitle>
          <BuilderMuted className="tabular-nums">
            {t('progress', { done, total: items.length })}
          </BuilderMuted>
        </div>
        <div className="moldy-phase-progress-track">
          <div className="moldy-phase-progress-fill" />
        </div>
      </div>

      <ol className="relative m-0 list-none p-0">
        <span aria-hidden className="moldy-phase-connector" />
        {items.map((todo) => (
          <li key={todo.id} className="moldy-phase-row">
            <PhaseDot status={todo.status} />
            <span className="moldy-phase-label" data-status={todo.status}>
              <span className="mr-2 moldy-ui-caption font-medium tabular-nums moldy-builder-color-muted">
                {String(todo.id).padStart(2, '0')}
              </span>
              {todo.name}
            </span>
            <StatusBadge status={todo.status} />
          </li>
        ))}
      </ol>
    </div>
  )
}

type ThreadMessageLite = {
  role?: string
  content?: readonly { type?: string; toolName?: string; toolCallId?: string }[]
}

export function PhaseTimelineRender({
  toolCallId,
  args,
}: {
  toolCallId: string
  args: TimelineArgs
}) {
  const latestId = useAuiState((s) => {
    const thread = (s as { thread?: { messages?: readonly ThreadMessageLite[] } }).thread
    return selectLatestPhaseTimelineId(thread?.messages ?? [])
  })
  if (latestId && latestId !== toolCallId) return null
  return (
    <div className="my-3">
      <ProgressRail todos={Array.isArray(args.todos) ? args.todos.filter(isPhaseTodo) : []} />
    </div>
  )
}

export function PhaseTimelineToolUI({
  toolCallId,
  args,
}: ToolCallMessagePartProps<TimelineArgs, unknown>) {
  return <PhaseTimelineRender toolCallId={toolCallId} args={args} />
}
