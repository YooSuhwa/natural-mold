import type { RunAgentInput } from '@ag-ui/core'

import type { ResourceContextReference } from '@/lib/chat/context/resource-context'
import {
  connectionRequirementsOf,
  type ConnectionRequirement,
} from '@/lib/chat/connection-requirement'

/** A file part of the blocked command, enough to attach it again to an edit. */
export interface ConnectionCommandFile {
  readonly id: string
  readonly type: 'image' | 'audio' | 'video' | 'document' | 'file'
  readonly mimeType: string | null
}

/**
 * The blocked start-stage command and what re-running it needs (spec 1-4). Edits and
 * regenerations keep the same `forwardedProps.moldy` (the start failure committed nothing, so
 * the checkpoint and expected head stay valid); every re-run gets a new run id.
 */
export type ConnectionCommand =
  | {
      readonly kind: 'send'
      /** `true` for the composer/runtime stream, `false` for a queue command. */
      readonly activate: boolean
      readonly text: string
      readonly attachmentIds: readonly string[]
      readonly resourceContext: readonly ResourceContextReference[]
      readonly strategy?: 'enqueue' | 'interrupt'
    }
  | {
      readonly kind: 'edit'
      readonly moldy: Readonly<Record<string, unknown>>
      /** `runConfig.custom` of the edit (moldy operation, resource context). */
      readonly runConfig: Readonly<Record<string, unknown>>
      /** AG-UI id of the edited message (the optimistic one the runtime added). */
      readonly messageId: string | null
      /**
       * AG-UI id of the last user or assistant record before the edited message (`null` for the
       * first message). It is only a fallback: the thread knows the edited message's parent.
       */
      readonly parentId: string | null
      readonly text: string
      readonly files: readonly ConnectionCommandFile[]
    }
  | {
      readonly kind: 'regenerate'
      readonly moldy: Readonly<Record<string, unknown>>
      readonly runConfig: Readonly<Record<string, unknown>>
      /** AG-UI id of the user message whose answer is regenerated. */
      readonly parentId: string | null
    }
  | { readonly kind: 'retry'; readonly retryInputId: string }

export type ConnectionCommandKind = ConnectionCommand['kind']

export interface ConnectionRequiredSignal {
  readonly conversationId: string
  readonly requirements: readonly ConnectionRequirement[]
  readonly command: ConnectionCommand
  readonly status: number
  readonly code: string
}

type Listener = (signal: ConnectionRequiredSignal) => void

const listeners = new Set<Listener>()

export function onConnectionRequired(listener: Listener): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

/** Only `MoldyAgUiAgent.request()` announces, for a POST /runs answer with details.connection. */
export function announceConnectionRequired(signal: ConnectionRequiredSignal): void {
  if (signal.requirements.length === 0) return
  for (const listener of listeners) listener(signal)
}

/**
 * The identity of a command: a re-run and a later submission of the same command share it, so a
 * card can tell its own re-run's answer from an unrelated one.
 */
export function connectionCommandKey(command: ConnectionCommand): string {
  switch (command.kind) {
    case 'send':
      return JSON.stringify(['send', command.text])
    case 'edit':
      return JSON.stringify(['edit', command.parentId, command.text])
    case 'regenerate':
      return JSON.stringify(['regenerate', command.parentId])
    case 'retry':
      return JSON.stringify(['retry', command.retryInputId])
  }
}

export interface ConnectionCommandAccepted {
  readonly conversationId: string
  readonly command: ConnectionCommand
}

type AcceptedListener = (accepted: ConnectionCommandAccepted) => void

const acceptedListeners = new Set<AcceptedListener>()

export function onConnectionCommandAccepted(listener: AcceptedListener): () => void {
  acceptedListeners.add(listener)
  return () => {
    acceptedListeners.delete(listener)
  }
}

/**
 * Only `MoldyAgUiAgent.submit()` announces, for an accepted POST /runs command (stream or
 * queue): a start-stage card for the same command is then out of date.
 */
export function announceConnectionCommandAccepted(accepted: ConnectionCommandAccepted): void {
  for (const listener of acceptedListeners) listener(accepted)
}

const claimedRetries = new Set<string>()

/**
 * A failed-run card claims the retry it starts, so a start-stage refusal of that retry stays on
 * the failed-run card instead of opening a second card above the composer. Returns the release.
 */
export function claimConnectionRetry(retryInputId: string): () => void {
  claimedRetries.add(retryInputId)
  return () => {
    claimedRetries.delete(retryInputId)
  }
}

export function isConnectionRetryClaimed(retryInputId: string): boolean {
  return claimedRetries.has(retryInputId)
}

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

const FILE_TYPES = new Set<ConnectionCommandFile['type']>([
  'image',
  'audio',
  'video',
  'document',
  'file',
])

function messageParts(message: RunAgentInput['messages'][number] | undefined) {
  if (!message || message.role !== 'user') return { text: '', files: [] }
  if (typeof message.content === 'string') return { text: message.content, files: [] }
  const texts: string[] = []
  const files: ConnectionCommandFile[] = []
  for (const part of message.content) {
    if (part.type === 'text') {
      texts.push(part.text)
      continue
    }
    const source = record(part.source)
    if (source.type !== 'file' || typeof source.value !== 'string') continue
    const type = FILE_TYPES.has(part.type as ConnectionCommandFile['type'])
      ? (part.type as ConnectionCommandFile['type'])
      : 'file'
    files.push({
      id: source.value,
      type,
      mimeType: typeof source.mimeType === 'string' ? source.mimeType : null,
    })
  }
  return { text: texts.join('\n'), files }
}

function strings(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === 'string')
    : []
}

/**
 * The command a POST /runs submission carries, read from the normalized command and the
 * runtime input (`input.messages` holds the whole transcript; `command.messages` only the
 * delta). `null` for resume submissions: they never show a start-stage card.
 */
export function connectionCommandOf(
  input: RunAgentInput,
  command: RunAgentInput,
  activate: boolean,
): ConnectionCommand | null {
  if (command.resume?.length || input.resume?.length) return null
  const moldy = record(record(command.forwardedProps).moldy)
  const runConfig = record(record(input.forwardedProps).runConfig)
  switch (moldy.operation) {
    case 'retry':
      return typeof moldy.retryInputId === 'string'
        ? { kind: 'retry', retryInputId: moldy.retryInputId }
        : null
    case 'regenerate':
      return {
        kind: 'regenerate',
        moldy,
        runConfig,
        parentId: input.messages.at(-1)?.id ?? null,
      }
    case 'edit': {
      const { text, files } = messageParts(command.messages[0])
      // Tool results and reasoning records carry ids of their own, not of a thread message.
      const parent = input.messages
        .slice(0, -1)
        .findLast((message) => message.role === 'user' || message.role === 'assistant')
      return {
        kind: 'edit',
        moldy,
        runConfig,
        messageId: input.messages.at(-1)?.id ?? null,
        parentId: parent?.id ?? null,
        text,
        files,
      }
    }
    case undefined: {
      const { text } = messageParts(command.messages[0])
      const resources = record(moldy.resourceContext).resources
      const strategy = moldy.strategy
      return {
        kind: 'send',
        activate,
        text,
        attachmentIds: strings(moldy.attachmentIds),
        resourceContext: Array.isArray(resources) ? (resources as ResourceContextReference[]) : [],
        ...(strategy === 'enqueue' || strategy === 'interrupt' ? { strategy } : {}),
      }
    }
    default:
      return null
  }
}

/**
 * The queue operation message of a submission the server refused for a missing connection.
 * It is a final answer (nothing was stored), so the queue does not reconcile it.
 */
export const CONNECTION_REQUIRED_OPERATION = 'connection_required'

/** The error `waitForChatQueueReceipt` rejects with for such a submission. */
export function connectionRequiredQueueError(): Error & { code: string } {
  return Object.assign(new Error('The chat input needs a connection first.'), {
    code: CONNECTION_REQUIRED_OPERATION,
  })
}

/**
 * Whether a failed submission was refused for a missing connection: an `ApiError` carrying
 * `details.connection`, or the queue receipt error above. The card comes from the signal, so
 * callers skip their generic failure toast and keep no request id for reuse.
 */
export function isConnectionRequiredFailure(error: unknown): boolean {
  if (connectionRequirementsOf(error).length > 0) return true
  return (
    error instanceof Error &&
    'code' in error &&
    (error as { code?: unknown }).code === CONNECTION_REQUIRED_OPERATION
  )
}
