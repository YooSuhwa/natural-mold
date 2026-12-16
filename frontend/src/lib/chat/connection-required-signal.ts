import type { RunAgentInput } from '@ag-ui/core'

import type { ResourceContextReference } from '@/lib/chat/context/resource-context'
import {
  connectionRequirementsOf,
  type ConnectionRequirement,
} from '@/lib/chat/connection-requirement'

export interface ConnectionCommandFile {
  readonly id: string
  readonly type: 'image' | 'audio' | 'video' | 'document' | 'file'
  readonly mimeType: string | null
}

export type ConnectionCommand =
  | {
      readonly kind: 'send'
      readonly activate: boolean
      readonly text: string
      readonly attachmentIds: readonly string[]
      readonly resourceContext: readonly ResourceContextReference[]
      readonly strategy?: 'enqueue' | 'interrupt'
    }
  | {
      readonly kind: 'edit'
      readonly moldy: Readonly<Record<string, unknown>>
      readonly runConfig: Readonly<Record<string, unknown>>
      readonly messageId: string | null
      readonly parentId: string | null
      readonly text: string
      readonly files: readonly ConnectionCommandFile[]
    }
  | {
      readonly kind: 'regenerate'
      readonly moldy: Readonly<Record<string, unknown>>
      readonly runConfig: Readonly<Record<string, unknown>>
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

export function announceConnectionRequired(signal: ConnectionRequiredSignal): void {
  if (signal.requirements.length === 0) return
  for (const listener of listeners) listener(signal)
}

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

export function announceConnectionCommandAccepted(accepted: ConnectionCommandAccepted): void {
  for (const listener of acceptedListeners) listener(accepted)
}

const claimedRetries = new Set<string>()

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

export const CONNECTION_REQUIRED_OPERATION = 'connection_required'

export function connectionRequiredQueueError(): Error & { code: string } {
  return Object.assign(new Error('The chat input needs a connection first.'), {
    code: CONNECTION_REQUIRED_OPERATION,
  })
}

export function isConnectionRequiredFailure(error: unknown): boolean {
  if (connectionRequirementsOf(error).length > 0) return true
  return (
    error instanceof Error &&
    'code' in error &&
    (error as { code?: unknown }).code === CONNECTION_REQUIRED_OPERATION
  )
}
