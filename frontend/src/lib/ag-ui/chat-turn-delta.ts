import type { Message } from '@/lib/types'
import {
  parseWireChatSnapshot,
  requireSameHistoryPolicy,
  type WireChatSnapshot,
} from './chat-history-types'

export function canAppendAgUiTurn(snapshot: WireChatSnapshot): boolean {
  return (
    snapshot.display?.conversation_source === 'ui' &&
    (snapshot.checkpointId !== null || snapshot.messages.length === 0) &&
    !snapshot.activeRunId &&
    !snapshot.failedPhysicalRunId &&
    !snapshot.interrupts.length &&
    !snapshot.subagents.length &&
    !snapshot.approvalDecisions?.length &&
    snapshot.messages.every(
      (message) =>
        message.role === 'user' || (message.role === 'assistant' && !message.toolCalls?.length),
    ) &&
    snapshot.messageLinks.every(
      (link) =>
        !link.siblingCheckpointIds?.length &&
        !link.referenceLabels?.length &&
        !link.agentResults?.length,
    )
  )
}

export function appendAgUiTurn(
  raw: unknown,
  previous: WireChatSnapshot,
  runId: string,
  serverMessages: readonly Message[],
): WireChatSnapshot {
  if (
    !raw ||
    typeof raw !== 'object' ||
    !('afterCheckpointId' in raw) ||
    raw.afterCheckpointId !== (previous.checkpointId ?? '') ||
    !('turn' in raw)
  )
    throw new Error('AG-UI turn history base mismatch')

  const turn = parseWireChatSnapshot(raw.turn, previous.threadId)
  requireSameHistoryPolicy(previous, turn)
  const nextDisplay = turn.display
  const oldDisplay = previous.display
  const [input, reply] = turn.messages
  const inputLink = turn.messageLinks.find((link) => link.messageId === input?.id)
  const replyLink = turn.messageLinks.find((link) => link.messageId === reply?.id)
  const oldIds = new Set(previous.messageLinks.map((link) => link.messageId))
  if (
    !canAppendAgUiTurn(turn) ||
    turn.messages.length !== 2 ||
    input?.role !== 'user' ||
    reply?.role !== 'assistant' ||
    inputLink?.parentMessageId !== null ||
    replyLink?.parentMessageId !== input.id ||
    turn.activeTipMessageId !== reply.id ||
    turn.runId !== runId ||
    turn.runStatus !== 'completed' ||
    !turn.checkpointId ||
    turn.checkpointId === previous.checkpointId ||
    !turn.latestPhysicalRunId ||
    replyLink.physicalRunId !== turn.latestPhysicalRunId ||
    !turn.cursor ||
    turn.messageLinks.some((link) => oldIds.has(link.messageId)) ||
    !oldDisplay ||
    !nextDisplay ||
    nextDisplay.messages.length !== 2 ||
    nextDisplay.active_run ||
    nextDisplay.latest_run?.id !== turn.latestPhysicalRunId ||
    nextDisplay.messages[0].id !== inputLink.uiMessageId ||
    nextDisplay.messages[1].id !== replyLink.uiMessageId
  )
    throw new Error('Invalid AG-UI turn history')

  const currentRows = new Map(serverMessages.map((row) => [row.id, row]))
  return {
    ...turn,
    messages: [...previous.messages, ...turn.messages],
    activities: [...previous.activities, ...turn.activities],
    messageLinks: [
      ...previous.messageLinks,
      ...turn.messageLinks.map((link) =>
        link === inputLink ? { ...link, parentMessageId: previous.activeTipMessageId } : link,
      ),
    ],
    display: {
      ...nextDisplay,
      messages: [
        ...(previous.outputPolicyVersion
          ? oldDisplay.messages
          : oldDisplay.messages.map((row) => currentRows.get(row.id) ?? row)),
        ...nextDisplay.messages,
      ],
      total_estimated_cost:
        (oldDisplay.total_estimated_cost ?? 0) + (nextDisplay.total_estimated_cost ?? 0),
    },
  }
}
