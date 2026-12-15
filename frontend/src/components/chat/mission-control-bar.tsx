'use client'

import { ListChecksIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { completedTodoCount, TodosBody } from '@/components/chat/deepagents-todos'
import { CollapsiblePill } from '@/components/chat/tool-ui/collapsible-pill'
import type { DeepAgentTodo } from '@/lib/chat/deepagents-state'

export function MissionControlBar({
  todos,
  live = true,
}: {
  readonly todos: readonly DeepAgentTodo[]
  readonly live?: boolean
}) {
  const t = useTranslations('chat.deepAgentsState')
  if (todos.length === 0) return null
  const done = completedTodoCount(todos)
  const allDone = done === todos.length
  if (!live && !allDone) return null
  const activeTodo = todos.find((todo) => todo.status === 'in_progress')
  const progress = t('tasks.progress', { done, total: todos.length })
  const summary = activeTodo
    ? `${progress} · ${t('tasks.current', { item: activeTodo.content })}`
    : progress
  return (
    <div
      className="border-b border-border/60 bg-background/95 px-4 py-1.5"
      data-moldy-mission-control="true"
    >
      <div className="mx-auto w-full max-w-3xl">
        <CollapsiblePill
          status={allDone ? 'success' : 'loading'}
          kind="thinking"
          title={t('tasks.title')}
          meta={summary}
          leadingIcon={ListChecksIcon}
          defaultExpanded={false}
          titleClassName="shrink-0"
        >
          <TodosBody todos={todos} />
        </CollapsiblePill>
      </div>
    </div>
  )
}
