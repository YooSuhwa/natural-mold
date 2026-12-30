'use client'

import type { AgUiSubagentSnapshot } from '@/lib/ag-ui/chat-history-children'
import { AgUiSubagentDetails, childFailure } from './ag-ui-subagent-details'
import { PanelRightOpenIcon } from 'lucide-react'
import { useAtomValue, useSetAtom } from 'jotai'
import { useTranslations } from 'next-intl'
import { CollapsiblePill, type PillStatus } from '@/components/chat/tool-ui/collapsible-pill'
import { useChatConversationId } from '@/components/chat/conversation-context'
import {
  useRequiresProjectedSubagent,
  useSubagentInlinePolicy,
  useSubagentSnapshot,
} from '@/lib/chat/langgraph-runtime/subagent-runtime'
import { chatRightRailAtom } from '@/lib/stores/chat-right-rail'
import { chatSubagentNamesAtom, resolveSubagentDisplayName } from '@/lib/stores/chat-subagent-names'

export interface SubagentCardFallback {
  readonly agentName: string
  readonly input: string
  readonly status: PillStatus
}

interface SubagentCardProps {
  readonly fallback: SubagentCardFallback
  readonly toolCallId: string
  readonly parentMessageId?: string
  readonly turnToolCallIds?: readonly string[]
}

const SNAPSHOT_STATUS: Record<AgUiSubagentSnapshot['status'], PillStatus> = {
  running: 'loading',
  complete: 'success',
  error: 'error',
}

const OUTPUT_SUMMARY_MAX_CHARS = 140

function outputSummaryLine(output: string): string {
  const line = output
    .split('\n')
    .map((part) => part.trim())
    .find(Boolean)
  if (!line) return ''
  return line.length > OUTPUT_SUMMARY_MAX_CHARS
    ? `${line.slice(0, OUTPUT_SUMMARY_MAX_CHARS)}…`
    : line
}

function SubagentHeaderMeta({
  input,
  summary,
}: {
  readonly input: string
  readonly summary?: string
}) {
  const lead = summary || input
  return (
    <span className="flex min-w-0 items-center gap-1 overflow-hidden">
      {lead ? (
        <span
          className={summary ? 'truncate text-foreground/80' : 'truncate'}
          data-moldy-subagent-summary={summary ? 'true' : undefined}
        >
          {lead}
        </span>
      ) : null}
    </span>
  )
}

export function SubagentCard({
  fallback,
  toolCallId,
  parentMessageId,
  turnToolCallIds,
}: SubagentCardProps) {
  const t = useTranslations('chat.toolUi.subAgent')
  const setRail = useSetAtom(chatRightRailAtom)
  const conversationId = useChatConversationId()
  const subagent = useSubagentSnapshot(toolCallId, parentMessageId)
  const inlinePolicy = useSubagentInlinePolicy(toolCallId, turnToolCallIds, parentMessageId)
  const subagentNames = useAtomValue(chatSubagentNamesAtom)
  const requiresProjection = useRequiresProjectedSubagent()
  if (requiresProjection && !subagent) return null
  const rawAgentName = subagent?.name ?? fallback.agentName
  const agentName = resolveSubagentDisplayName(
    conversationId ? subagentNames[conversationId] : undefined,
    rawAgentName,
    t('fallbackName'),
  )
  const input = subagent ? (subagent.taskInput ?? '') : fallback.input
  const status =
    subagent?.outcome === 'cancelled'
      ? 'cancelled'
      : subagent
        ? SNAPSHOT_STATUS[subagent.status]
        : fallback.status
  const failure = subagent && childFailure(subagent)
  const summary = failure
    ? t(failure)
    : subagent?.status === 'complete' && subagent.output
      ? outputSummaryLine(subagent.output)
      : ''
  const canRenderScopedDetails =
    subagent !== null && !subagent.childTaskId && inlinePolicy.canRenderInlineDetails
  const openRail = () =>
    setRail({
      mode: 'subagent',
      subagent: subagent
        ? {
            conversationId,
            toolCallId,
            subagentRunId: subagent.subagentRunId,
            childTaskId: subagent.childTaskId,
            agentName: '',
          }
        : { conversationId, toolCallId, agentName, input },
    })

  return (
    <CollapsiblePill
      kind="subagent"
      status={status}
      title={agentName}
      titleClassName="shrink-0 max-w-full whitespace-normal break-words [overflow-wrap:anywhere]"
      meta={<SubagentHeaderMeta input={input || t('invocation')} summary={summary} />}
      defaultExpanded={canRenderScopedDetails ? inlinePolicy.defaultExpanded : false}
      onClick={canRenderScopedDetails ? undefined : openRail}
      renderBody={
        canRenderScopedDetails
          ? () => <AgUiSubagentDetails child={subagent} showFailure={false} />
          : undefined
      }
      trailing={
        <button
          type="button"
          className="inline-flex size-6 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground"
          aria-label={t('openDetails')}
          onClick={(event) => {
            event.stopPropagation()
            openRail()
          }}
        >
          <PanelRightOpenIcon className="size-3.5" />
        </button>
      }
    />
  )
}
