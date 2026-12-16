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

import {
  addResourceContextReference,
  parseResourceContextReferences,
  resourceContextReferenceSchema,
  type AddResourceContextResult,
  type ResourceContextReference,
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

export interface StartConnectionComposer {
  readonly addReferences: (references: readonly ResourceContextReference[]) => void
  readonly queueSend?: (steer: boolean) => void | Promise<void>
  readonly sendQueued?: (steer: boolean) => Promise<void>
}

export const StartConnectionComposerContext =
  createContext<RefObject<StartConnectionComposer | null> | null>(null)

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
  readonly baseline: ComposerBaseline | null
  readonly refusal: ConnectionCheckFailedStatus | null
  readonly editParent?: { readonly id: string | null } | null
  readonly status?: 'connectedEdited' | 'connectedSend'
  readonly deferred?: ResendReason
}

type ResendReason = 'auto' | 'recheck' | 'retry'

type Runtime = Pick<AssistantRuntime, 'thread'>

interface ComposerBaseline {
  readonly text: string
  readonly attachmentIds: readonly string[]
  readonly quote: { readonly text: string; readonly messageId: string } | undefined
  readonly references: string
}

type ComposerDraft = ReturnType<Runtime['thread']['composer']['getState']>

function draftReferences(draft: ComposerDraft): readonly ResourceContextReference[] {
  const parsed = parseResourceContextReferences(draft.runConfig.custom?.resource_context)
  return parsed.success ? parsed.data : []
}

function referencesKey(references: readonly ResourceContextReference[]) {
  return JSON.stringify(
    references
      .map((reference) => {
        const parsed = resourceContextReferenceSchema.safeParse(reference)
        return JSON.stringify(parsed.success ? parsed.data : reference)
      })
      .sort(),
  )
}

function baselineOf(
  draft: ComposerDraft,
  text: string,
  sentReferences: readonly ResourceContextReference[],
): ComposerBaseline {
  const references = sentReferences.reduce<readonly ResourceContextReference[]>(
    (current, reference) => addResourceContextReference(current, reference).refs,
    [],
  )
  return {
    text,
    attachmentIds: draft.attachments.map((attachment) => attachment.id),
    quote: draft.quote,
    references: referencesKey(references),
  }
}

function unchanged(draft: ComposerDraft, baseline: ComposerBaseline) {
  return (
    draft.text === baseline.text &&
    referencesKey(draftReferences(draft)) === baseline.references &&
    draft.attachments.length === baseline.attachmentIds.length &&
    draft.attachments.every(
      (attachment, index) => attachment.id === baseline.attachmentIds[index],
    ) &&
    draft.quote?.text === baseline.quote?.text &&
    draft.quote?.messageId === baseline.quote?.messageId
  )
}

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

function threadMessageId(runtime: Runtime, wireId: string | null): string | null {
  if (wireId === null) return null
  const found = runtime.thread.getState().messages.find((message) => hasWireId(message, wireId))
  return found?.id ?? wireId
}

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
  const recheck = useRef<{ readonly key: string } | null>(null)

  useEffect(
    () =>
      onConnectionRequired((signal) => {
        if (signal.conversationId !== conversationId) return
        const { command } = signal
        if (command.kind === 'retry' && isConnectionRetryClaimed(command.retryInputId)) return
        let restored: ConnectionRestoredText | null = null
        let baseline: ComposerBaseline | null = null
        let editParent: StartConnectionCardState['editParent']
        if (command.kind === 'send') {
          const composer = runtime.thread.composer
          const draft = composer.getState()
          const hadAttachments = command.attachmentIds.length > 0
          if (!command.activate) {
            baseline =
              draft.text === command.text &&
              draft.attachments.length === command.attachmentIds.length &&
              referencesKey(draftReferences(draft)) === referencesKey(command.resourceContext)
                ? baselineOf(draft, command.text, command.resourceContext)
                : null
          } else if (!draft.text.trim() && draft.attachments.length === 0) {
            composer.setText(command.text)
            if (command.resourceContext.length)
              composerSlot.current?.addReferences(command.resourceContext)
            restored = { kind: 'restored', hadAttachments }
            baseline = hadAttachments
              ? null
              : baselineOf(draft, command.text, command.resourceContext)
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
            ? {
                ...shown,
                status: current.baseline === null ? 'connectedSend' : 'connectedEdited',
                deferred: undefined,
              }
            : shown,
        )
      if (command.kind === 'edit' && !current.editParent) {
        edited()
        return
      }
      if (command.kind === 'send') {
        const composer = runtime.thread.composer
        if (current.baseline === null || !unchanged(composer.getState(), current.baseline)) {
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
