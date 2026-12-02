import { createContext } from 'react'
import type { ThreadMessage } from '@assistant-ui/react'
import { z } from 'zod'
import type { AgUiMessageLink } from './chat-history-types'

export type ChatMessageIdentity = Pick<ThreadMessage, 'id' | 'metadata'>

/** A saved or acknowledged user message carries the server's policy, including an explicit off. */
export function mayDisplayUserInput(
  message: Pick<ThreadMessage, 'role' | 'metadata'>,
  policyVersion?: string | null,
) {
  if (policyVersion === undefined || message.role !== 'user') return true
  const checked = message.metadata?.custom?.moldyOutputPolicyVersion
  return policyVersion === null
    ? checked === null || typeof checked === 'string'
    : checked === policyVersion
}

/** The SDK can assign the reply a local ID before it receives the model's text message ID. */
export function wireChatMessageId(message: ChatMessageIdentity): string {
  const namespace = message.metadata?.custom?.agui
  if (
    namespace &&
    typeof namespace === 'object' &&
    'messageId' in namespace &&
    typeof namespace.messageId === 'string' &&
    namespace.messageId.trim()
  )
    return namespace.messageId
  return message.id
}

export const AgUiInboxMessageContext = createContext<ReadonlySet<string>>(new Set())

export const AgUiSteerMessageContext = createContext<ReadonlySet<string>>(new Set())

export function isSteerBubble(message: ChatMessageIdentity, liveIds: ReadonlySet<string>): boolean {
  return message.metadata?.custom?.isSteer === true || liveIds.has(wireChatMessageId(message))
}

/** Only the final answer in a turn with a supplement owns the run controls. */
export function steeredAnswerPosition(
  messages: readonly ThreadMessage[],
  index: number,
  liveIds: ReadonlySet<string>,
): 'earlier' | 'final' | null {
  let hasLaterAnswer = false
  for (let i = index + 1; i < messages.length; i++) {
    const later = messages[i]
    if (isSteerBubble(later, liveIds)) return 'earlier'
    if (later.role === 'user') break
    if (later.role === 'assistant') hasLaterAnswer = true
  }
  for (let i = index - 1; i >= 0; i--) {
    const earlier = messages[i]
    if (isSteerBubble(earlier, liveIds)) return hasLaterAnswer ? 'earlier' : 'final'
    if (earlier.role === 'user') break
  }
  return null
}

export function storedChatMessageId(message: ChatMessageIdentity): string | undefined {
  const publicId = message.metadata?.custom?.publicMessageId
  return typeof publicId === 'string' && publicId.trim() ? publicId : undefined
}

/** A historical target is actionable after the selected branch, including its tip, is on screen. */
export function canBranchFromChatMessage(
  message: ChatMessageIdentity,
  head: ThreadMessage | undefined,
) {
  const target = message.metadata?.custom
  const parent = target?.parentCheckpointId
  const selected = target?.moldySelectedCheckpointId
  return (
    typeof parent === 'string' &&
    !!parent.trim() &&
    typeof selected === 'string' &&
    !!selected &&
    selected === head?.metadata?.custom?.moldySelectedCheckpointId &&
    !(head.role === 'assistant' && head.status.type === 'requires-action')
  )
}

/** Only a unique root transcript row can be the target of a normal message action. */
export function findChatMessageLink(
  message: ChatMessageIdentity,
  links: readonly AgUiMessageLink[],
) {
  const wire = wireChatMessageId(message)
  const stored = storedChatMessageId(message)
  const candidates = links.filter(
    (link) =>
      !link.subagentRunId &&
      (link.messageId === wire || (wire === message.id && link.uiMessageId === message.id)) &&
      (!stored || link.uiMessageId === stored),
  )
  return candidates.length === 1 ? candidates[0] : undefined
}

const feedbackId = z.string().uuid()

export function storedFeedbackTarget(
  message: ChatMessageIdentity,
  links: readonly AgUiMessageLink[],
) {
  const id = findChatMessageLink(message, links)?.uiMessageId
  return id && feedbackId.safeParse(id).success ? id : undefined
}
