'use client'

import { AuiIf, useAuiState } from '@assistant-ui/react'
import { useMemo } from 'react'
import { DeepAgentsStatePanel } from '@/components/chat/deepagents-state-panel'
import { RunActivityStrip } from '@/components/chat/run-activity-strip'
import { SubagentProgress } from '@/components/chat/subagent-progress'
import { WittyLoadingMessage } from '@/components/chat/witty-loading'
import { cn } from '@/lib/utils'
import { useAgUiStateFiles } from '@/lib/ag-ui/activity-context'
import type { RunActivity } from '@/lib/chat/activity-types'
import type { DeepAgentsStateSnapshot } from '@/lib/chat/deepagents-state'
import { useSubagentProgressSummary } from '@/lib/chat/langgraph-runtime/subagent-runtime'

interface StreamingMessageLoadingIndicatorProps {
  readonly actor?: string
  readonly activities?: readonly RunActivity[]
  readonly deepAgentsState?: DeepAgentsStateSnapshot
  readonly className?: string
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function isStreamingMessageMetadata(metadata: unknown): boolean {
  if (!isRecord(metadata) || !isRecord(metadata.custom)) return false
  return metadata.custom.isStreamingMessage === true
}

function isRunningMessageStatus(status: unknown): boolean {
  return isRecord(status) && status.type === 'running'
}

export function isStreamingMessageState(message: unknown): boolean {
  if (!isRecord(message)) return false
  if (isStreamingMessageMetadata(message.metadata)) return true
  return isRunningMessageStatus(message.status)
}

function useIsStreamingMessage(): boolean {
  return useAuiState((s) => isStreamingMessageState(s.message))
}

function currentTurnSubagentToolCallIds(activities: readonly RunActivity[]): readonly string[] {
  const ids = new Set<string>()
  for (const activity of activities) {
    if (activity.kind === 'subagent' && activity.toolCallId) ids.add(activity.toolCallId)
  }
  return Array.from(ids)
}

function isVisibleProgressActivity(activity: RunActivity): boolean {
  return (
    activity.kind !== 'interrupt' &&
    activity.kind !== 'responding' &&
    activity.status !== 'complete' &&
    activity.status !== 'cancelled'
  )
}

export function ThreadToolProgress({
  actor,
  activities,
}: {
  actor?: string
  activities: readonly RunActivity[]
}) {
  if (activities.some((a) => a.status === 'requires_action' || a.terminalRunStatus)) return null
  const pending = activities.some(
    (a) => a.kind === 'tool' && (a.status === 'running' || a.status === 'pending'),
  )
  const last = activities.findLast((a) => a.kind === 'tool' && a.namespace.length === 0)
  const preparingAnswer =
    last?.status === 'complete' &&
    (last.title === 'export_saved_pdf' ||
      last.title === 'compose_studio_draft' ||
      last.title === 'execute_in_skill')
  if (!pending && !preparingAnswer) return null
  return (
    <AuiIf
      condition={(s) =>
        s.thread.isRunning &&
        !s.thread.messages.some(
          (message) => message.role === 'assistant' && isStreamingMessageState(message),
        )
      }
    >
      {pending ? (
        <div data-slot="streaming-status-panel" className="min-w-0 pl-10" role="status">
          <RunActivityStrip actor={actor} activities={activities} />
        </div>
      ) : last ? (
        <WittyLoadingMessage
          key={last.id}
          runKey={last.runId}
          lastTool={last.title}
          className="pl-10"
        />
      ) : null}
    </AuiIf>
  )
}

export function StreamingMessageLoadingIndicator({
  actor,
  activities = [],
  deepAgentsState,
  className,
}: StreamingMessageLoadingIndicatorProps) {
  const isStreamingMessage = useIsStreamingMessage()
  const semanticActivities = useMemo(
    () => activities.filter((activity) => activity.kind !== 'interrupt'),
    [activities],
  )
  const progressActivities = useMemo(
    () => semanticActivities.filter(isVisibleProgressActivity),
    [semanticActivities],
  )
  const subagentToolCallIds = useMemo(
    () => currentTurnSubagentToolCallIds(semanticActivities),
    [semanticActivities],
  )
  const hasText = useAuiState((state) =>
    state.message.parts.some((part) => part.type === 'text' && part.text.trim().length > 0),
  )
  const messageId = useAuiState((state) => state.message.id)
  const subagentProgress = useSubagentProgressSummary(subagentToolCallIds, messageId)
  const agUiFiles = useAgUiStateFiles()
  if (!isStreamingMessage || activities.some((a) => a.status === 'requires_action')) return null
  const times = activities.map((a) => Date.parse(a.startedAt ?? '')).filter(Number.isFinite)
  const startedAt = times.length ? Math.min(...times) : undefined
  const liveKey = activities[0]?.runId || messageId
  const lastTool = semanticActivities.findLast((a) => a.kind === 'tool' && a.namespace.length === 0)
  const hasActivities = progressActivities.length > 0
  const files = agUiFiles?.files ?? deepAgentsState?.files
  const filesState = files?.length ? { todos: deepAgentsState?.todos ?? [], files } : null
  const hasSubagentProgress = subagentProgress.total > 0
  const hasStatusPanel = hasActivities || filesState !== null || hasSubagentProgress
  const waitingAfterToolError =
    !hasSubagentProgress &&
    hasActivities &&
    progressActivities.every((a) => a.status === 'error' && !a.terminalRunStatus)

  return (
    <AuiIf condition={(s) => s.thread.isRunning}>
      {hasStatusPanel && (
        <div
          className={cn('mb-1 flex flex-col gap-1.5', className)}
          data-slot="streaming-status-panel"
        >
          {filesState ? (
            <DeepAgentsStatePanel
              state={filesState}
              showTodos={false}
              onOpenPreview={agUiFiles?.openPreview}
            />
          ) : null}
          {hasSubagentProgress ? <SubagentProgress summary={subagentProgress} /> : null}
          {hasActivities ? (
            <RunActivityStrip actor={actor} activities={semanticActivities} />
          ) : null}
        </div>
      )}
      {(!hasStatusPanel || waitingAfterToolError) && (
        <WittyLoadingMessage
          key={liveKey}
          runKey={liveKey}
          lastTool={lastTool?.status === 'complete' ? lastTool.title : undefined}
          afterToolError={lastTool?.status === 'error'}
          startedAt={startedAt}
          responding={hasText}
          className={cn('pointer-events-none mb-1 px-1', className)}
        />
      )}
    </AuiIf>
  )
}
