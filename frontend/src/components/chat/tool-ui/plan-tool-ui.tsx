'use client'

import type { ToolCallMessagePartProps } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import { CheckCircle2Icon, CircleDotIcon, CircleIcon } from 'lucide-react'
import { CollapsiblePill, pillStatusFromAssistantUi } from './collapsible-pill'
import { useToolStatusType } from './tool-status'
import { cn } from '@/lib/utils'

interface TodoItem {
  content: string
  status?: 'completed' | 'in_progress' | 'pending'
}

interface WriteTodosArgs {
  todos?: TodoItem[]
  items?: TodoItem[]
}

const STATUS_MAP = {
  completed: {
    Icon: CheckCircle2Icon,
    color: 'text-status-success',
    bg: 'bg-status-success/10',
    labelKey: 'completed',
  },
  in_progress: {
    Icon: CircleDotIcon,
    color: 'text-primary-strong-text',
    bg: 'bg-primary/10',
    labelKey: 'inProgress',
  },
  pending: {
    Icon: CircleIcon,
    color: 'text-muted-foreground',
    bg: 'bg-muted',
    labelKey: 'pending',
  },
} as const

export function PlanToolUI({
  args,
  result,
  status,
}: ToolCallMessagePartProps<WriteTodosArgs, string>) {
  return <PlanToolView args={args} result={result} transportStatus={status.type} />
}

function normalizeTodoItems(args: WriteTodosArgs | undefined): TodoItem[] {
  const raw = args?.todos ?? args?.items
  if (!Array.isArray(raw)) return []
  return raw.filter(
    (item): item is TodoItem =>
      typeof item === 'object' &&
      item !== null &&
      typeof (item as { content?: unknown }).content === 'string',
  )
}

function PlanToolView({
  args,
  result,
  transportStatus,
}: {
  args: WriteTodosArgs
  result: unknown
  transportStatus: string
}) {
  const statusType = useToolStatusType(transportStatus, result)
  const t = useTranslations('chat.toolCall.plan')
  const items = normalizeTodoItems(args)
  const isRunning = statusType === 'running'
  const completed = items.filter((it) => it.status === 'completed').length
  const meta = isRunning
    ? t('loading')
    : statusType === 'unconfirmed'
      ? t('unconfirmed')
      : items.length > 0
        ? `${completed}/${items.length}`
        : undefined

  const body =
    items.length > 0 ? (
      <div>
        {items.map((item, i) => {
          const s = STATUS_MAP[item.status ?? 'pending'] ?? STATUS_MAP.pending
          const isLast = i === items.length - 1
          return (
            <div key={i} className="flex items-start gap-2">
              <div className="flex flex-col items-center">
                <div
                  className={cn(
                    'flex size-5 shrink-0 items-center justify-center rounded-full',
                    s.bg,
                  )}
                >
                  <s.Icon className={cn('size-3', s.color)} />
                </div>
                {!isLast && <div className="h-4 w-px bg-border" />}
              </div>
              <div className="flex flex-1 items-start justify-between gap-2 pb-2">
                <span
                  className={cn(
                    'leading-5',
                    item.status === 'completed' && 'text-muted-foreground line-through',
                  )}
                >
                  {item.content}
                </span>
                <span className={cn('shrink-0 rounded-full px-1.5 py-0.5 text-xs', s.bg, s.color)}>
                  {t(s.labelKey)}
                </span>
              </div>
            </div>
          )
        })}
      </div>
    ) : undefined

  return (
    <CollapsiblePill
      kind="tool"
      status={pillStatusFromAssistantUi(statusType)}
      title={t('title')}
      meta={meta}
      defaultExpanded={false}
    >
      {body}
    </CollapsiblePill>
  )
}
