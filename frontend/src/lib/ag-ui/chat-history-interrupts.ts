import type { Interrupt } from '@ag-ui/core'
import type {
  ThreadAssistantMessage,
  ThreadAssistantMessagePart,
  ThreadMessage,
  ToolCallMessagePart,
} from '@assistant-ui/react'
import { hashKey } from '@tanstack/react-query'
import { z } from 'zod'
import { standardInterruptToToolCalls } from '@/lib/chat/standard-interrupt'
import { isReadOnlyAgUiInterrupt, moldyAgUiInterruptPayloads } from './chat-actions-interrupts'
import { AUTH_REQUIRED_ACTION } from '@/lib/chat/auth-required-interrupt'
import type { AgUiHistoryChild } from './chat-history-children'

interface RestoreContext {
  readonly runId: string | null
  readonly headId: string | null
  readonly children: readonly AgUiHistoryChild[]
}

const waiting = { type: 'requires-action', reason: 'interrupt' } as const
const decisionToolNames = new Set(['ask_user', 'request_approval', AUTH_REQUIRED_ACTION])
const jsonArguments = z.record(z.string(), z.json())
const builderRespondCards = new Set(['image_choice', 'image_approval', 'avatar_proposal'])
const avatarCardFields = ['card_id', 'proposal_revision', 'appearance'] as const

function avatarCardArgs(toolArgs: unknown): Record<string, unknown> {
  if (!toolArgs || typeof toolArgs !== 'object' || Array.isArray(toolArgs)) return {}
  const source = toolArgs as Record<string, unknown>
  return Object.fromEntries(
    avatarCardFields.filter((field) => field in source).map((field) => [field, source[field]]),
  )
}

function builderCardName(action: { name: string; args: Record<string, unknown> }) {
  const phase = action.args.phase
  if (action.name === 'builder_review') {
    if (phase === 3 || phase === 4) return 'recommendation_approval'
    if (phase === 5) return 'prompt_approval'
    if (phase === 8) return 'draft_approval'
  }
  if (phase === 6 && builderRespondCards.has(action.name)) return action.name
  return null
}

function sdkMetadata(message: ThreadAssistantMessage): Record<string, unknown> {
  const value: unknown = message.metadata.custom.agui
  return value && typeof value === 'object' && !Array.isArray(value) ? { ...value } : {}
}

function pendingCards(
  message: ThreadAssistantMessage,
  slots: readonly Interrupt[],
  readOnlyBatch: boolean,
): ThreadAssistantMessagePart[] {
  const content = message.content.filter(
    (part) =>
      !(
        readOnlyBatch &&
        part.type === 'tool-call' &&
        part.result === undefined &&
        decisionToolNames.has(part.toolName)
      ),
  )
  const byId = new Map(slots.map((slot) => [slot.id, slot]))
  const payloads = readOnlyBatch ? [] : moldyAgUiInterruptPayloads(slots)
  for (const payload of payloads) {
    const slot = byId.get(payload.interrupt_id)
    for (const [actionIndex, call] of standardInterruptToToolCalls(payload).entries()) {
      if (!call.id) continue
      const args = jsonArguments.safeParse(call.args)
      if (!args.success) continue
      const action = payload.action_requests[actionIndex]
      const builderName = builderCardName(action)
      if (builderName) {
        const matches = content.flatMap((part, index) =>
          part.type === 'tool-call' &&
          part.result === undefined &&
          part.toolName === builderName &&
          part.args.phase === action.args.phase
            ? [{ part, index }]
            : [],
        )
        const match = matches.length === 1 ? matches[0] : undefined
        const image = builderRespondCards.has(builderName)
        if (match || image) {
          const metadata = { ...args.data }
          const avatar = builderName === 'avatar_proposal' ? avatarCardArgs(metadata.tool_args) : {}
          delete metadata.tool_name
          delete metadata.tool_args
          const toolCallId = match?.part.toolCallId ?? call.id
          const cardArgs = {
            ...(match?.part.args ?? { phase: 6 }),
            ...avatar,
            ...metadata,
            approval_id: toolCallId,
          }
          const card: ToolCallMessagePart = {
            type: 'tool-call',
            toolCallId,
            toolName: builderName,
            args: cardArgs,
            argsText: JSON.stringify(cardArgs),
            providerExecuted: true,
          }
          if (match) content[match.index] = card
          else content.push(card)
          continue
        }
      }
      let index = content.findIndex(
        (part) =>
          part.type === 'tool-call' &&
          part.result === undefined &&
          (part.toolCallId === call.id ||
            (payload.action_requests.length === 1 && part.toolCallId === slot?.toolCallId)),
      )
      if (index < 0 && !slot?.toolCallId) {
        const key = hashKey([action.name, action.args])
        const matches = content.flatMap((part, offset) =>
          part.type === 'tool-call' &&
          part.result === undefined &&
          !part.messages?.length &&
          !part.args.hitl_interrupt_id &&
          hashKey([part.toolName, part.args]) === key
            ? [offset]
            : [],
        )
        if (matches.length === 1) index = matches[0]
      }
      const previous = index >= 0 ? content[index] : undefined
      const original = previous?.type === 'tool-call' ? previous : undefined
      const approvalId =
        original?.toolName === 'request_approval' &&
        original.toolCallId === call.id &&
        typeof original.args.approval_id === 'string'
          ? original.args.approval_id
          : (original?.toolCallId ?? call.id)
      const cardArgs = { ...args.data, approval_id: approvalId }
      const next: ToolCallMessagePart = {
        type: 'tool-call',
        toolCallId: call.name === 'request_approval' ? call.id : approvalId,
        toolName: call.name,
        args: cardArgs,
        argsText: JSON.stringify(cardArgs),
        providerExecuted: true,
      }
      if (index < 0) content.push(next)
      else content[index] = next
    }
  }
  for (const slot of slots) {
    if (
      (readOnlyBatch ||
        slot.reason === 'moldy.workflow_wait' ||
        slot.reason === 'moldy.input_required') &&
      slot.message &&
      !content.some((part) => part.type === 'text' && part.text === slot.message)
    ) {
      content.push({ type: 'text', text: slot.message })
    }
  }
  return content
}

function markWaiting(
  message: ThreadAssistantMessage,
  slots: readonly Interrupt[],
  content: readonly ThreadAssistantMessagePart[],
): ThreadAssistantMessage {
  const custom = message.metadata.custom
  return {
    ...message,
    status: waiting,
    content,
    metadata: {
      ...message.metadata,
      custom: { ...custom, agui: { ...sdkMetadata(message), interrupts: [...slots] } },
    },
  }
}

function restoreChildren(
  message: ThreadAssistantMessage,
  parentRunId: string | null,
  context: RestoreContext,
  byOwner: ReadonlyMap<string, Interrupt[]>,
  readOnlyBatch: boolean,
): ThreadAssistantMessage {
  const content = message.content.map((part) => {
    if (part.type !== 'tool-call' || !part.messages?.length) return part
    const nested = part.messages.map((child) => {
      if (child.role !== 'assistant') return child
      const record = context.children.find((row) => row.subagentRunId === child.id)
      if (
        !record ||
        record.parentToolCallId !== part.toolCallId ||
        (record.parentSubagentRunId ?? null) !== parentRunId
      )
        return child
      if (
        parentRunId === null &&
        record.parentMessageId &&
        record.parentMessageId !== message.id &&
        record.parentMessageId !== sdkMetadata(message).messageId
      ) {
        return child
      }
      const restored = restoreChildren(child, child.id, context, byOwner, readOnlyBatch)
      const pending = byOwner
        .get(child.id)
        ?.filter((slot) => !record.interruptIds?.length || record.interruptIds.includes(slot.id))
      return pending?.length && record.status === 'interrupted'
        ? markWaiting(restored, pending, pendingCards(restored, pending, readOnlyBatch))
        : restored
    })
    return { ...part, messages: nested }
  })
  return { ...message, content }
}

function createPendingHead(
  messages: readonly ThreadMessage[],
  slots: readonly Interrupt[],
  context: RestoreContext,
  tip: ThreadMessage | undefined,
): ThreadAssistantMessage {
  const key = JSON.stringify([context.runId, context.headId, slots.map((slot) => slot.id).sort()])
  let id = `moldy-interrupt:${key}`
  const existing = new Set(messages.map((message) => message.id))
  while (existing.has(id)) id += '#'
  return {
    id,
    role: 'assistant',
    createdAt: tip?.createdAt ?? new Date(0),
    content: [],
    status: waiting,
    metadata: {
      unstable_state: null,
      unstable_annotations: [],
      unstable_data: [],
      steps: [],
      custom: { moldyInterruptParentId: context.headId },
    },
  }
}

export function restoreAgUiInterrupts(
  messages: readonly ThreadMessage[],
  interrupts: readonly Interrupt[],
  context: RestoreContext,
): ThreadMessage[] {
  if (!interrupts.length) return [...messages]
  const tip = messages.find((message) => message.id === context.headId)
  if (messages.length && !tip) return [...messages]

  const readOnlyBatch = interrupts.some(isReadOnlyAgUiInterrupt)
  const byOwner = new Map<string, Interrupt[]>()
  const rootSlots: Interrupt[] = []
  for (const slot of interrupts) {
    if (!slot.subagentRunId) rootSlots.push(slot)
    else {
      const owned = byOwner.get(slot.subagentRunId) ?? []
      owned.push(slot)
      byOwner.set(slot.subagentRunId, owned)
    }
  }

  const restored = messages.map((message) =>
    byOwner.size && message.role === 'assistant'
      ? restoreChildren(message, null, context, byOwner, readOnlyBatch)
      : message,
  )
  const tipIndex = restored.findIndex((message) => message.id === context.headId)
  const current = restored[tipIndex]
  const head =
    current?.role === 'assistant' ? current : createPendingHead(restored, interrupts, context, tip)
  const waitingHead = markWaiting(head, interrupts, pendingCards(head, rootSlots, readOnlyBatch))
  if (current?.role === 'assistant') restored[tipIndex] = waitingHead
  else restored.push(waitingHead)
  return restored
}
