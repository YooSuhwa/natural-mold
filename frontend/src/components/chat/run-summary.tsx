'use client'

import { createContext, useContext, useState } from 'react'
import { useAuiState } from '@assistant-ui/react'
import { describeTool } from '@/lib/display/tool-labels'
import { resolveSubagentDisplayName } from '@/lib/stores/chat-subagent-names'
import { ChevronDownIcon, Clock3Icon, ListTreeIcon, NetworkIcon, WrenchIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { RecoveredPartialResponse } from './recovered-partial-response'
import { useChatConversationId } from '@/components/chat/conversation-context'
import { useMessageRunSummary } from '@/lib/hooks/use-message-run-summary'
import { storedChatMessageId, wireChatMessageId } from '@/lib/ag-ui/chat-message-identity'
import { UsageBreakdownPopover } from './token-usage-popover'
import { cn } from '@/lib/utils'
import type { RunSummary, RunSummaryActivity } from '@/lib/chat/run-summary-model'

export const CanceledRunSummaryContext = createContext<RunSummary | null>(null)

export function CanceledRunSummary() {
  const summary = useContext(CanceledRunSummaryContext)
  const t = useTranslations('chat.page')
  if (!summary) return null
  return (
    <div role="status" className="space-y-2">
      <p className="text-sm text-muted-foreground">{t('canceled')}</p>
      <RunSummaryPanel summary={summary} />
    </div>
  )
}

function formatRunDuration(
  elapsedMs: number | null,
  t: ReturnType<typeof useTranslations<'chat.activity'>>,
): string | null {
  if (elapsedMs === null || !Number.isFinite(elapsedMs)) return null
  const seconds = Math.max(0, elapsedMs) / 1000
  if (seconds < 60) {
    return t('durationSeconds', {
      count: seconds < 10 ? Number(seconds.toFixed(1)) : Math.round(seconds),
    })
  }
  const totalSeconds = Math.round(seconds)
  const minutes = Math.floor(totalSeconds / 60)
  const remaining = totalSeconds % 60
  return t('durationMinutesSeconds', { minutes, seconds: remaining })
}

function countText(value: number | null): string {
  return value === null ? '–' : String(value)
}

function completeTotal(root: number | null, descendant: number | null): number | null {
  return root === null || descendant === null ? null : root + descendant
}

function activityName(activity: RunSummaryActivity): string {
  return activity.name ?? activity.kind
}

function liveActivityText(
  t: ReturnType<typeof useTranslations<'chat.activity'>>,
  activity: RunSummaryActivity | undefined,
): string | null {
  if (!activity || activity.status === undefined) return null
  const name = activityName(activity)
  if (activity.kind === 'tool') return t('tool', { name })
  if (activity.kind === 'subagent' || activity.kind === 'background_subagent') {
    return t('subagent', { name })
  }
  const labels: Partial<Record<string, string>> = {
    thinking: t('thinking'),
    planning: t('planning'),
    artifact: t('artifact'),
    memory: t('memory'),
    compaction: t('compaction'),
    interrupt: t('interrupt'),
    checkpoint: t('checkpoint'),
    responding: t('responding'),
    reconnecting: t('reconnecting'),
    done: t('done'),
    error: t('error'),
  }
  return labels[activity.kind] ?? name
}

function ObservedWait({ nowMs }: { nowMs: number }) {
  const t = useTranslations('chat.activity')
  const [firstSeen] = useState(() => Date.now())
  const wait = nowMs - firstSeen
  if (wait < 30_000) return null
  return (
    <span className="inline-flex items-center gap-1 tabular-nums" aria-live="off">
      <Clock3Icon className="size-3.5" aria-hidden />
      {t('observedWait', { duration: formatRunDuration(wait, t) ?? '' })}
    </span>
  )
}

export function RunSummaryPanel({
  actor,
  summary,
  nowMs,
}: {
  readonly nowMs?: number
  readonly actor?: string
  readonly summary: RunSummary
}) {
  const t = useTranslations('chat.activity')
  const catalog = useTranslations('tool.catalog')
  const tAgent = useTranslations('chat.toolUi.subAgent')
  const defaultAgent = useTranslations('chat')('defaultAgentName')
  function displayName(activity: RunSummaryActivity) {
    if (activity.kind === 'model_usage') return t('modelResponse')
    if (activity.kind === 'tool' || activity.kind === 'tool_call')
      return describeTool(activity.name ?? undefined, catalog).display_name
    if (
      activity.kind === 'subagent' ||
      activity.kind === 'background_subagent' ||
      activity.kind === 'subagent_call'
    )
      return resolveSubagentDisplayName(undefined, activity.name ?? '', tAgent('fallbackName'))
    return activityName(activity)
  }
  const conversationId = useChatConversationId()
  const tRecovery = useTranslations('chat.page.recovery')
  const [expanded, setExpanded] = useState(false)
  const elapsed =
    summary.isLive && (summary.elapsedMs ?? 0) < 30000
      ? null
      : formatRunDuration(summary.elapsedMs, t)
  const toolTotal = completeTotal(summary.rootToolCalls, summary.descendantToolCalls)
  const subagentTotal = completeTotal(summary.rootSubagentCalls, summary.descendantSubagentCalls)
  const currentActivity = summary.isLive
    ? summary.activities.findLast((row) => row.status === 'running' || row.status === 'pending')
    : undefined
  const hasWork =
    (toolTotal ?? 0) > 0 ||
    (subagentTotal ?? 0) > 0 ||
    summary.activities.some((row) => !['responding', 'thinking', 'done'].includes(row.kind))
  if (
    !hasWork &&
    !summary.isLive &&
    summary.status === 'completed' &&
    !summary.recoveryError &&
    !summary.modelName &&
    !summary.refusalRetried &&
    !summary.activityTruncated
  )
    return null
  const hasDetails =
    hasWork || summary.recoveryError || summary.activityTruncated || summary.activities.length > 0
  const currentActivityText = liveActivityText(
    t,
    currentActivity ? { ...currentActivity, name: displayName(currentActivity) } : undefined,
  )
  const lastActivityOffset = Math.max(0, ...summary.activities.map((a) => a.elapsedMs ?? 0))
  const idleMs = summary.isLive ? (summary.elapsedMs ?? 0) - lastActivityOffset : 0

  return (
    <section
      className="moldy-muted-panel w-full overflow-hidden"
      aria-label={t('summaryAria')}
      data-run-id={summary.runId}
      data-testid="run-summary"
    >
      <div className="flex min-h-9 flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-xs text-muted-foreground">
        {currentActivity && summary.elapsedMs === null && nowMs !== undefined ? (
          <ObservedWait key={JSON.stringify([summary.runId, currentActivity.key])} nowMs={nowMs} />
        ) : null}
        {elapsed && (
          <span className="inline-flex items-center gap-1 tabular-nums">
            <Clock3Icon className="size-3.5" aria-hidden />
            {elapsed}
          </span>
        )}
        {toolTotal !== null && toolTotal > 0 && (
          <span className="inline-flex items-center gap-1 tabular-nums">
            <WrenchIcon className="size-3.5" aria-hidden />
            {t('toolTotal', { count: countText(toolTotal) })}
          </span>
        )}
        {subagentTotal !== null && subagentTotal > 0 && (
          <span className="inline-flex items-center gap-1 tabular-nums">
            <NetworkIcon className="size-3.5" aria-hidden />
            {t('subagentTotal', { count: countText(subagentTotal) })}
          </span>
        )}
        {summary.modelName && (
          <span className="min-w-0 [overflow-wrap:anywhere]">
            {t('modelUsed', { name: summary.modelName })}
          </span>
        )}
        {summary.refusalRetried && <span>{t('refusalRetried')}</span>}
        {currentActivityText ? (
          <span
            className="min-w-0 break-words text-foreground"
            role="status"
            aria-atomic="true"
            data-kind={currentActivity?.kind}
            data-status={currentActivity?.status}
          >
            {actor || defaultAgent} · {currentActivityText}
          </span>
        ) : null}
        {idleMs >= 60000 &&
          currentActivity &&
          !['interrupt', 'error', 'reconnecting'].includes(currentActivity.kind) && (
            <span aria-live="off">
              {t('sinceActivity', {
                duration: formatRunDuration(idleMs, t) ?? '',
              })}
            </span>
          )}
        {hasDetails && (
          <button
            type="button"
            className="ml-auto inline-flex min-h-6 items-center gap-1 rounded-md px-1.5 py-0.5 font-medium text-foreground transition-colors hover:bg-accent"
            aria-expanded={expanded}
            onClick={() => setExpanded((value) => !value)}
          >
            {expanded ? t('hideDetails') : t('showDetails')}
            <ChevronDownIcon
              className={cn('size-3.5 transition-transform', expanded && 'rotate-180')}
              aria-hidden
            />
          </button>
        )}
      </div>
      {expanded ? (
        <div className="border-t px-3 py-2">
          {summary.recoveryError && (
            <p className="mb-2 text-xs text-foreground">{tRecovery(summary.recoveryError)}</p>
          )}
          {summary.recoveryError === 'recovery_output_started' && conversationId && (
            <RecoveredPartialResponse conversationId={conversationId} runId={summary.runId} />
          )}
          <dl className="mb-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs text-muted-foreground">
            <div className="flex items-center justify-between gap-2">
              <dt>{t('rootTools')}</dt>
              <dd className="tabular-nums text-foreground">{countText(summary.rootToolCalls)}</dd>
            </div>
            <div className="flex items-center justify-between gap-2">
              <dt>{t('descendantTools')}</dt>
              <dd className="tabular-nums text-foreground">
                {countText(summary.descendantToolCalls)}
              </dd>
            </div>
            <div className="flex items-center justify-between gap-2">
              <dt>{t('rootSubagents')}</dt>
              <dd className="tabular-nums text-foreground">
                {countText(summary.rootSubagentCalls)}
              </dd>
            </div>
            <div className="flex items-center justify-between gap-2">
              <dt>{t('descendantSubagents')}</dt>
              <dd className="tabular-nums text-foreground">
                {countText(summary.descendantSubagentCalls)}
              </dd>
            </div>
          </dl>
          <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-foreground">
            <ListTreeIcon className="size-3.5" aria-hidden />
            {t('history')}
          </div>
          <ol className="space-y-1.5">
            {summary.activityTruncated ? (
              <li className="text-xs text-muted-foreground">{t('truncated')}</li>
            ) : null}
            {summary.activities.map((activity) => {
              const activityElapsed = formatRunDuration(activity.elapsedMs, t)
              const label =
                activity.name === activity.kind &&
                activity.status !== undefined &&
                !['tool', 'subagent', 'background_subagent'].includes(activity.kind)
                  ? (liveActivityText(t, activity) ?? activityName(activity))
                  : displayName(activity)
              return (
                <li
                  key={activity.key}
                  className="flex min-w-0 items-start justify-between gap-3 text-xs"
                  data-activity-kind={activity.kind}
                >
                  <span className="min-w-0 truncate text-foreground">{label}</span>
                  {activityElapsed ? (
                    <span className="shrink-0 tabular-nums text-muted-foreground">
                      {t('activityElapsed', { value: activityElapsed })}
                    </span>
                  ) : null}
                </li>
              )
            })}
          </ol>
        </div>
      ) : null}
    </section>
  )
}

export function MessageRunSummary({ showTokenUsage = false }: { showTokenUsage?: boolean }) {
  const canceled = useContext(CanceledRunSummaryContext)
  const conversationId = useChatConversationId()
  const messageId = useAuiState((state) =>
    state.message
      ? (storedChatMessageId(state.message) ?? wireChatMessageId(state.message))
      : undefined,
  )
  const threadIsRunning = useAuiState((state) => state.thread.isRunning)
  const messageIdsSignature = useAuiState((state) =>
    state.thread.messages
      .filter((message) => message.role !== 'user')
      .map((message) => storedChatMessageId(message) ?? wireChatMessageId(message))
      .join(','),
  )
  const visibleMessageIds = messageIdsSignature ? messageIdsSignature.split(',') : []
  const { summary } = useMessageRunSummary(
    conversationId,
    messageId,
    visibleMessageIds,
    threadIsRunning,
  )
  if (!summary || summary.runId === canceled?.runId) return null
  return (
    <>
      <RunSummaryPanel summary={summary} />
      {showTokenUsage && <UsageBreakdownPopover usage={summary.usage} />}
    </>
  )
}
