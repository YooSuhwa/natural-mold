import { z } from 'zod'
import {
  parseWireChatSnapshot,
  requireSameHistoryPolicy,
  type WireChatSnapshot,
} from './chat-history-types'

const historyPage = z.object({
  history: z.unknown(),
  before: z.string().min(1).nullable(),
  olderCursor: z.string().min(1).nullable(),
  olderTipMessageId: z.string().min(1).nullable(),
})

export function parseHistoryPage(value: unknown, conversationId: string) {
  const { history, ...paging } = historyPage.parse(value)
  const snapshot = parseWireChatSnapshot(history, conversationId)
  if (
    Boolean(paging.olderCursor) !== Boolean(paging.olderTipMessageId) ||
    (paging.olderCursor && snapshot.messages[0]?.id !== paging.olderCursor)
  )
    throw new Error('Invalid AG-UI history page boundary')
  return { snapshot, ...paging }
}

export type ChatHistoryPage = ReturnType<typeof parseHistoryPage>

export function prependHistoryPage(
  current: WireChatSnapshot,
  older: ChatHistoryPage,
  before: string,
  expectedTip: string | null,
): WireChatSnapshot {
  const history = older.snapshot
  requireSameHistoryPolicy(current, history)
  const olderIds = new Set(history.messageLinks.map((link) => link.messageId))
  if (
    older.before !== before ||
    !expectedTip ||
    history.activeTipMessageId !== expectedTip ||
    !olderIds.has(expectedTip) ||
    current.checkpointId !== history.checkpointId ||
    current.messages[0]?.id !== before ||
    current.messageLinks.some((link) => olderIds.has(link.messageId)) ||
    !current.display ||
    !history.display
  )
    throw new Error('AG-UI history page no longer matches the visible branch')
  return {
    ...current,
    messages: [...history.messages, ...current.messages],
    approvalDecisions: [...(history.approvalDecisions ?? []), ...(current.approvalDecisions ?? [])],
    subagents: [...history.subagents, ...current.subagents],
    activities: [...history.activities, ...current.activities],
    messageLinks: [
      ...history.messageLinks,
      ...current.messageLinks.map((link) =>
        link.messageId === before ? { ...link, parentMessageId: expectedTip } : link,
      ),
    ],
    display: {
      ...current.display,
      messages: [...history.display.messages, ...current.display.messages],
    },
  }
}
