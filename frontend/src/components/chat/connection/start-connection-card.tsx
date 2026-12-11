'use client'

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type RefObject,
} from 'react'
import type { AssistantRuntime, CompleteAttachment } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import type {
  AddResourceContextResult,
  ResourceContextReference,
} from '@/lib/chat/context/resource-context'
import {
  refusalStatusOf,
  type ConnectionCheckFailedStatus,
} from '@/lib/chat/connection-requirement'
import {
  connectionCommandKey,
  isConnectionRequiredFailure,
  isConnectionRetryClaimed,
  onConnectionCommandAccepted,
  onConnectionRequired,
  type ConnectionCommand,
  type ConnectionCommandFile,
  type ConnectionRequiredSignal,
} from '@/lib/chat/connection-required-signal'
import { reportClientWarning } from '@/lib/logging/client-logger'

import { ConnectionRequiredCard, type ConnectionRestoredText } from './connection-required-card'

/** What only the thread composer owns: its resource-context chips and its queue send. */
export interface StartConnectionComposer {
  readonly addReferences: (references: readonly ResourceContextReference[]) => void
  /** Set while the composer routes sends to the server queue. */
  readonly queueSend?: (steer: boolean) => void | Promise<void>
  /** The composer's queue send, for re-running a blocked queue command. */
  readonly sendQueued?: (steer: boolean) => Promise<void>
}

export const StartConnectionComposerContext =
  createContext<RefObject<StartConnectionComposer | null> | null>(null)

/**
 * Mounted inside the thread composer next to QuoteComposerBridge. It lends the start-stage
 * card the resource-context composer (`setRunConfig` alone is dropped while the composer has
 * no references) and the queue send.
 */
export function ConnectionComposerBridge({
  addReference,
  queueSend,
  sendQueued,
}: {
  readonly addReference: (reference: ResourceContextReference) => AddResourceContextResult
  readonly queueSend?: (steer: boolean) => void | Promise<void>
  readonly sendQueued?: (steer: boolean) => Promise<void>
}) {
  const slotRef = useContext(StartConnectionComposerContext)
  const pendingRef = useRef<ResourceContextReference[]>([])
  const addRef = useRef(addReference)
  // `addReference` closes over the current references, so one is added per render: each
  // accepted add re-renders the composer with a new `addReference`, which adds the next.
  const drain = useCallback(() => {
    while (pendingRef.current.length > 0) {
      const next = pendingRef.current.shift()
      if (next && addRef.current(next).kind === 'added') return
    }
  }, [])
  useLayoutEffect(() => {
    addRef.current = addReference
    drain()
  }, [addReference, drain])
  useLayoutEffect(() => {
    if (!slotRef) return
    const bridge: StartConnectionComposer = {
      addReferences: (references) => {
        pendingRef.current.push(...references)
        drain()
      },
      queueSend,
      sendQueued,
    }
    slotRef.current = bridge
    return () => {
      if (slotRef.current === bridge) slotRef.current = null
    }
  }, [slotRef, drain, queueSend, sendQueued])
  return null
}

export interface StartConnectionCardState {
  readonly id: number
  readonly conversationId: string
  readonly signal: ConnectionRequiredSignal
  readonly restored: ConnectionRestoredText | null
  /**
   * The composer text an automatic re-send expects (`send` only). `null` means the card never
   * sends by itself: the text was not restored, or the attachments must be added again.
   */
  readonly baseline: string | null
  /**
   * The first status line of a card the server showed again for the card's own "다시 확인"
   * re-run; any later status of the card replaces it.
   */
  readonly refusal: ConnectionCheckFailedStatus | null
  /** `edit` only: the thread message the re-run hangs under, `null` when it cannot be found. */
  readonly editParent?: { readonly id: string | null } | null
  /** Final status line: the command cannot be re-run as it was. */
  readonly status?: 'connectedEdited'
  /** A re-run waiting for the current run to settle. */
  readonly deferred?: ResendReason
}

type ResendReason = 'auto' | 'recheck' | 'retry'

type Runtime = Pick<AssistantRuntime, 'thread'>

function attachmentOf(file: ConnectionCommandFile): CompleteAttachment {
  const mimeType = file.mimeType ?? 'application/octet-stream'
  return {
    id: file.id,
    type: file.type === 'image' ? 'image' : file.type === 'document' ? 'document' : 'file',
    name: file.id,
    contentType: mimeType,
    status: { type: 'complete' },
    content: [{ type: 'file', sourceType: 'id', data: file.id, mimeType }],
  }
}

/** Whether a thread message has this AG-UI id (an agent-named record keeps its local id). */
function hasWireId(message: { readonly id: string; readonly metadata?: unknown }, wireId: string) {
  if (message.id === wireId) return true
  const custom = (message.metadata as { custom?: { agui?: unknown } } | undefined)?.custom
  const agui = custom?.agui
  return (
    typeof agui === 'object' &&
    agui !== null &&
    (agui as { messageId?: unknown }).messageId === wireId
  )
}

/** The thread id of an AG-UI message id (an agent-named record keeps its local id). */
function threadMessageId(runtime: Runtime, wireId: string | null): string | null {
  if (wireId === null) return null
  const found = runtime.thread.getState().messages.find((message) => hasWireId(message, wireId))
  return found?.id ?? wireId
}

/**
 * Where a blocked edit hangs, read while the runtime still holds the optimistic edited message.
 * Falls back to the last user or assistant record of the transcript when it is a thread message;
 * `null` when neither is found, so the card never appends the edit at the head.
 */
function editParentOf(
  runtime: Runtime,
  command: Extract<ConnectionCommand, { kind: 'edit' }>,
): { readonly id: string | null } | null {
  const { messageId, parentId } = command
  if (messageId !== null) {
    const edited = runtime.thread
      .export()
      .messages.find(({ message }) => hasWireId(message, messageId))
    if (edited) return { id: edited.parentId }
  }
  if (parentId === null) return { id: null }
  const parent = runtime.thread.getState().messages.find((message) => hasWireId(message, parentId))
  return parent ? { id: parent.id } : null
}

/**
 * Start-stage connection cards (spec 1-4). It listens to the connection-required signal of
 * this conversation, puts a blocked composer send back in the composer (only when the composer
 * is empty), and re-runs the same command with a new run id exactly once per card: when every
 * required item is ready, on "다시 시도" of a transient item, or on "다시 확인" of items the card
 * cannot verify (the server then decides).
 */
export function useStartConnectionCard({
  conversationId,
  runtime,
  retryInput,
}: {
  readonly conversationId: string
  readonly runtime: Runtime
  readonly retryInput: (inputId: string) => Promise<void>
}) {
  const t = useTranslations('chat.page')
  const composerSlot = useRef<StartConnectionComposer | null>(null)
  const [card, setCard] = useState<StartConnectionCardState | null>(null)
  const sequence = useRef(0)
  const resent = useRef<number | null>(null)
  /** The command a "다시 확인" re-run is running, until the server answers it. */
  const recheck = useRef<{ readonly key: string } | null>(null)

  useEffect(
    () =>
      onConnectionRequired((signal) => {
        if (signal.conversationId !== conversationId) return
        const { command } = signal
        // The failed-run card that started this retry shows the refusal itself.
        if (command.kind === 'retry' && isConnectionRetryClaimed(command.retryInputId)) return
        let restored: ConnectionRestoredText | null = null
        let baseline: string | null = null
        let editParent: StartConnectionCardState['editParent']
        if (command.kind === 'send') {
          const composer = runtime.thread.composer
          const draft = composer.getState()
          const hadAttachments = command.attachmentIds.length > 0
          if (!command.activate) {
            // Queue sends keep the draft in the composer; nothing to restore. Text typed while
            // the request was in flight is not what was sent, so it is never sent by itself.
            baseline = draft.text === command.text ? command.text : null
          } else if (!draft.text.trim() && draft.attachments.length === 0) {
            composer.setText(command.text)
            if (command.resourceContext.length)
              composerSlot.current?.addReferences(command.resourceContext)
            restored = { kind: 'restored', hadAttachments }
            baseline = hadAttachments ? null : command.text
          } else {
            restored = { kind: 'textNotRestored', text: command.text, hadAttachments }
          }
        } else if (command.kind === 'edit') {
          editParent = editParentOf(runtime, command)
        }
        const rechecked = recheck.current?.key === connectionCommandKey(command)
        recheck.current = null
        sequence.current += 1
        setCard({
          id: sequence.current,
          conversationId,
          signal,
          restored,
          baseline,
          refusal: rechecked ? refusalStatusOf(signal.requirements) : null,
          ...(command.kind === 'edit' ? { editParent } : {}),
        })
      }),
    [conversationId, runtime],
  )

  useEffect(
    () =>
      onConnectionCommandAccepted((accepted) => {
        if (accepted.conversationId !== conversationId) return
        // The blocked command went through another way (the queue composer, a retry button).
        const key = connectionCommandKey(accepted.command)
        if (recheck.current?.key === key) recheck.current = null
        setCard((shown) =>
          shown && connectionCommandKey(shown.signal.command) === key ? null : shown,
        )
      }),
    [conversationId],
  )

  const clear = useCallback(() => {
    recheck.current = null
    setCard(null)
  }, [])

  /** A runtime re-run failed for another reason: its later answers are not the re-check's. */
  const rerunFailed = useCallback(() => {
    recheck.current = null
  }, [])

  const run = useCallback(
    (current: StartConnectionCardState, reason: ResendReason) => {
      const { command } = current.signal
      const token = reason === 'recheck' ? { key: connectionCommandKey(command) } : null
      const settled = () => {
        if (token && recheck.current === token) recheck.current = null
      }
      const dismiss = () => {
        resent.current = current.id
        recheck.current = token
        setCard((shown) => (shown?.id === current.id ? null : shown))
      }
      const edited = () =>
        setCard((shown) =>
          shown?.id === current.id
            ? { ...shown, status: 'connectedEdited', deferred: undefined }
            : shown,
        )
      if (command.kind === 'edit' && !current.editParent) {
        edited()
        return
      }
      if (command.kind === 'send') {
        const composer = runtime.thread.composer
        if (current.baseline === null || composer.getState().text !== current.baseline) {
          edited()
          return
        }
        const bridge = composerSlot.current
        if (command.activate) {
          if (bridge?.queueSend) {
            dismiss()
            void Promise.resolve(bridge.queueSend(false)).then(settled, settled)
            return
          }
        } else if (bridge?.sendQueued) {
          dismiss()
          void bridge.sendQueued(command.strategy === 'interrupt').then(settled, settled)
          return
        }
      }
      if (runtime.thread.getState().isRunning) {
        setCard((shown) =>
          shown?.id === current.id && shown.deferred !== reason
            ? { ...shown, deferred: reason }
            : shown,
        )
        return
      }
      dismiss()
      switch (command.kind) {
        case 'send':
          runtime.thread.composer.send()
          return
        case 'edit':
          runtime.thread.append({
            parentId: current.editParent?.id ?? null,
            role: 'user',
            content: command.text ? [{ type: 'text', text: command.text }] : [],
            attachments: command.files.map(attachmentOf),
            runConfig: { custom: { ...command.runConfig } },
          })
          return
        case 'regenerate':
          runtime.thread.startRun({
            parentId: threadMessageId(runtime, command.parentId),
            runConfig: { custom: { ...command.runConfig } },
          })
          return
        case 'retry':
          void retryInput(command.retryInputId)
            .catch((error: unknown) => {
              if (isConnectionRequiredFailure(error)) return
              reportClientWarning('StartConnectionCard', 'Could not retry the failed input', error)
              toast.error(t('runFailed'))
            })
            .finally(settled)
      }
    },
    [retryInput, runtime, t],
  )

  const resend = useCallback(
    (current: StartConnectionCardState, reason: ResendReason) => {
      // Exactly one re-run per card, whatever mix of completion signals arrives.
      if (resent.current === current.id) return
      run(current, reason)
    },
    [run],
  )

  useEffect(() => {
    const deferred = card?.deferred
    if (!card || !deferred || card.conversationId !== conversationId) return
    const check = () => {
      if (!runtime.thread.getState().isRunning) resend(card, deferred)
    }
    const unsubscribe = runtime.thread.subscribe(check)
    check()
    return unsubscribe
  }, [card, conversationId, resend, runtime])

  const shown = card && card.conversationId === conversationId ? card : null
  return { card: shown, clear, rerunFailed, resend, composerSlot }
}

export function StartConnectionCard({
  card,
  agentId,
  onResend,
  onDismiss,
}: {
  readonly card: StartConnectionCardState
  readonly agentId: string
  readonly onResend: (card: StartConnectionCardState, reason: ResendReason) => void
  readonly onDismiss: () => void
}) {
  return (
    <ConnectionRequiredCard
      key={card.id}
      requirements={card.signal.requirements}
      surface="start"
      agentId={agentId}
      restored={card.restored}
      status={card.status}
      initialStatus={card.refusal}
      initiallyAttempted={card.refusal !== null}
      onAllDone={() => onResend(card, 'auto')}
      onRecheck={() => onResend(card, 'recheck')}
      onRetry={() => onResend(card, 'retry')}
      onCancel={onDismiss}
      className="mb-2"
    />
  )
}
