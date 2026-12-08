import type { ThreadMessageLike, useExternalMessageConverter } from '@assistant-ui/react'
import type { Message } from '@/lib/types'
import { parseTimestamp } from '@/lib/utils/format-relative-time'

export type MessageForRender = Message & { readonly terminalNoticeBoundary?: boolean }

type ConvertedMessage = useExternalMessageConverter.Message

function buildBranchMeta(message: Message): Record<string, unknown> | null {
  if (!message.siblings || message.siblings.length <= 1) return null
  return {
    branches: message.siblings,
    siblingCheckpointIds: message.sibling_checkpoint_ids ?? [],
    activeBranchId: message.id,
    branchCheckpointId: message.branch_checkpoint_id ?? null,
    branchIndex: message.branch_index ?? null,
    branchTotal: message.branch_total ?? null,
  }
}

export const convertMessage: useExternalMessageConverter.Callback<MessageForRender> = (
  message,
): ConvertedMessage => {
  if (message.role === 'tool') {
    return {
      role: 'tool' as const,
      toolCallId: message.tool_call_id ?? '',
      result: message.content,
    }
  }

  if (message.role === 'user') {
    const userMsg: ConvertedMessage = {
      role: 'user' as const,
      id: message.id,
      content: message.content,
      createdAt: parseTimestamp(message.created_at),
    }
    const userBranchMeta = buildBranchMeta(message)
    if (userBranchMeta || message.is_inbox_input) {
      ;(userMsg as unknown as { metadata: unknown }).metadata = {
        custom: { ...userBranchMeta, ...(message.is_inbox_input && { isInboxInput: true }) },
      }
    }
    return userMsg
  }

  type ContentPart =
    | { type: 'text'; text: string }
    | { type: 'tool-call'; toolCallId: string; toolName: string; args: Record<string, unknown> }
  const parts: ContentPart[] = []

  if (message.content) {
    parts.push({ type: 'text', text: message.content })
  }

  if (message.tool_calls) {
    for (const tc of message.tool_calls) {
      parts.push({
        type: 'tool-call',
        toolCallId: tc.id ?? `tc-${tc.name}`,
        toolName: tc.name,
        args: tc.args as Record<string, unknown>,
      })
    }
  }

  const result: ConvertedMessage = {
    role: 'assistant' as const,
    id: message.id,
    ...(message.terminalNoticeBoundary && { convertConfig: { joinStrategy: 'none' as const } }),
    content: parts.length > 0 ? (parts as ThreadMessageLike['content']) : '',
    createdAt: new Date(message.created_at),
  }
  const assistantBranchMeta = buildBranchMeta(message)

  const isStreamingMessage = message.id.startsWith('stream-')

  const artifacts = message.artifacts?.length ? message.artifacts : null

  const isRecoveryNotice = message.id.startsWith('moldy-failed-')
  if (
    message.feedback ||
    assistantBranchMeta ||
    message.usage ||
    isStreamingMessage ||
    artifacts ||
    isRecoveryNotice
  ) {
    const customMeta: Record<string, unknown> = { ...(assistantBranchMeta ?? {}) }
    if (isRecoveryNotice) customMeta.terminalNotice = 'failed'
    if (isStreamingMessage) {
      customMeta.isStreamingMessage = true
    }
    if (message.usage) {
      customMeta.usage = message.usage
    }
    if (artifacts) {
      customMeta.artifacts = artifacts
    }
    const meta: Record<string, unknown> = { custom: customMeta }
    if (message.feedback) {
      meta.submittedFeedback = {
        type: message.feedback.rating === 'up' ? 'positive' : 'negative',
      }
    }
    ;(result as unknown as { metadata: unknown }).metadata = meta
  }
  return result
}
