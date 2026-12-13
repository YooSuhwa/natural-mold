'use client'

import { useId } from 'react'
import { NetworkIcon } from 'lucide-react'
import { useAtomValue, useSetAtom } from 'jotai'
import { useTranslations } from 'next-intl'
import {
  childDisplayStatus,
  isAgUiSubagentSnapshot,
} from '@/components/chat/ag-ui-subagent-details'
import { useChatConversationId } from '@/components/chat/conversation-context'
import { useSubagentSnapshots } from '@/lib/chat/langgraph-runtime/subagent-runtime'
import { chatRightRailAtom } from '@/lib/stores/chat-right-rail'
import { chatSubagentNamesAtom, resolveSubagentDisplayName } from '@/lib/stores/chat-subagent-names'
import { childTaskLabels } from '@/lib/chat/child-task-labels'
import { cn } from '@/lib/utils'
import { type ChildTask } from '@/lib/hooks/use-child-tasks'

const STATUS_DOT_CLASS: Record<ChildTask['status'], string> = {
  running: 'bg-status-info animate-pulse',
  completed: 'bg-status-success',
  awaiting_approval: 'bg-status-info',
  cancelled: 'bg-muted-foreground',
  failed: 'bg-status-danger',
}

function TeamChip({
  status,
  nested,
  title,
  showBrief,
  displayName,
  onOpen,
}: {
  readonly status: ChildTask['status']
  readonly nested?: boolean
  readonly title?: string
  readonly showBrief?: boolean
  readonly displayName: string
  readonly onOpen: () => void
}) {
  const t = useTranslations('chat.teamStrip')
  const statusId = useId()
  const state = useTranslations('chat.childTasks')
  return (
    <button
      type="button"
      onClick={onOpen}
      title={title || displayName}
      aria-label={t('chipLabel', { name: displayName })}
      aria-describedby={statusId}
      data-moldy-team-chip={status === 'completed' ? 'complete' : status}
      className={cn(
        'inline-flex max-w-48 shrink-0 items-center gap-1.5 rounded-full border border-border/60',
        'bg-background px-2.5 py-0.5 text-xs text-foreground/85 transition-colors',
        'hover:bg-accent hover:text-foreground',
      )}
    >
      {nested ? (
        <span aria-hidden className="shrink-0 text-muted-foreground">
          ↳
        </span>
      ) : null}
      <span
        aria-hidden
        className={cn('size-1.5 shrink-0 rounded-full', STATUS_DOT_CLASS[status])}
      />
      <span className="truncate">{displayName}</span>
      <span id={statusId} className="shrink-0 text-muted-foreground">
        {state(`status.${status}`)}
      </span>
      {showBrief && title && <span className="truncate text-muted-foreground">{title}</span>}
    </button>
  )
}

export function SubagentTeamStrip({
  tasks = [],
  allowLegacy = true,
}: {
  readonly tasks?: readonly ChildTask[]
  readonly allowLegacy?: boolean
} = {}) {
  const t = useTranslations('chat.teamStrip')
  const fallback = useTranslations('chat.toolUi.subAgent')('fallbackName')
  const snapshots = useSubagentSnapshots()
  const conversationId = useChatConversationId()
  const subagentNames = useAtomValue(chatSubagentNamesAtom)
  const setRail = useSetAtom(chatRightRailAtom)

  if ((!allowLegacy || snapshots.length === 0) && tasks.length === 0) return null

  const names = conversationId ? subagentNames[conversationId] : undefined
  const labels = childTaskLabels(tasks, names, fallback)
  const taskIds = new Set(tasks.map((task) => task.id))
  const legacyCalls = new Set(tasks.map((task) => task.tool_call_id))
  const transient = allowLegacy
    ? snapshots.filter((snapshot) =>
        isAgUiSubagentSnapshot(snapshot)
          ? !snapshot.childTaskId || !taskIds.has(snapshot.childTaskId)
          : !legacyCalls.has(snapshot.id),
      )
    : []
  const states = [...transient.map(childDisplayStatus), ...tasks.map((task) => task.status)]
  const running = states.filter((status) => status === 'running').length
  const done = states.filter((status) => status === 'completed').length
  const total = states.length

  return (
    <div
      className="border-b border-border/60 bg-background/95 px-4 py-1.5"
      data-moldy-team-strip="true"
    >
      <div className="mx-auto flex w-full max-w-3xl items-center gap-2">
        <span className="flex shrink-0 items-center gap-1.5 text-xs font-medium text-muted-foreground">
          <NetworkIcon aria-hidden className="size-3.5" />
          {t('title')}
        </span>
        <div className="flex min-w-0 flex-1 items-center gap-1.5 overflow-x-auto">
          {tasks.map((task) => {
            const displayName = labels.get(task.id) ?? task.role
            return (
              <TeamChip
                key={task.id}
                status={task.status}
                displayName={displayName}
                title={task.brief ?? undefined}
                showBrief={
                  displayName !== task.brief &&
                  displayName !== resolveSubagentDisplayName(names, task.role)
                }
                onOpen={() =>
                  setRail({
                    mode: 'subagent',
                    subagent: {
                      conversationId,
                      childTaskId: task.id,
                      toolCallId: task.tool_call_id,
                      agentName: displayName,
                    },
                  })
                }
              />
            )
          })}
          {transient.map((snapshot) => {
            const displayName = resolveSubagentDisplayName(
              names,
              snapshot.name,
              isAgUiSubagentSnapshot(snapshot) ? fallback : undefined,
            )
            const runId = isAgUiSubagentSnapshot(snapshot) ? snapshot.subagentRunId : undefined
            return (
              <TeamChip
                key={runId ?? snapshot.id}
                status={childDisplayStatus(snapshot)}
                nested={snapshot.depth > 1}
                title={snapshot.taskInput ?? undefined}
                displayName={displayName}
                onOpen={() =>
                  setRail({
                    mode: 'subagent',
                    subagent: {
                      conversationId,
                      toolCallId: snapshot.id,
                      ...(runId !== undefined
                        ? { subagentRunId: runId, agentName: '' }
                        : { agentName: displayName, input: snapshot.taskInput ?? '' }),
                    },
                  })
                }
              />
            )
          })}
        </div>
        <span className="shrink-0 text-xs text-muted-foreground">
          {running > 0 ? t('runningMeta', { count: running }) : t('doneMeta', { done, total })}
        </span>
      </div>
    </div>
  )
}
