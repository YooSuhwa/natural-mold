import type { AppendMessage, ExternalThreadQueueAdapter } from '@assistant-ui/react'
import { ApiError } from '@/lib/api/errors'
import { conversationAccessDenied } from '@/lib/chat-runs/conversation-access'
import { conversationGateFailure } from '@/lib/chat-runs/conversation-gate-error'
import {
  CONNECTION_REQUIRED_OPERATION,
  isConnectionRequiredFailure,
} from '@/lib/chat/connection-required-signal'

import type {
  ConversationRunInput,
  ConversationRunInputList,
} from '@/lib/api/conversation-run-inputs'
import { editableInputFromMessage, queueItemFromInput } from './queue-message-projection'
import type {
  QueueOperationState,
  QueueRunStartAcceptance,
  ServerMessageQueueController,
  ServerMessageQueueOptions,
  ServerMessageQueueSnapshot,
} from './server-message-queue-contract'
import { createClaimedRunTracker } from './server-message-queue-claimed-runs'
import {
  errorMessage,
  reconciledQueueOperation,
  reorderedInputs,
  replaceInput,
} from './server-message-queue-mutations'

export type {
  QueueRunStartAcceptance,
  ServerMessageQueueApi,
  ServerMessageQueueController,
} from './server-message-queue-contract'

export function shouldRouteComposerToServerQueue(
  snapshot: ServerMessageQueueSnapshot,
  runtimeIsRunning: boolean,
): boolean {
  if (runtimeIsRunning || snapshot.queuePaused || snapshot.rejectedSubmission !== null) return true
  if (snapshot.items.some((item) => item.status === 'pending')) return true
  return (
    snapshot.lastOperation.kind === 'sending' ||
    snapshot.lastOperation.kind === 'reconciling' ||
    snapshot.lastOperation.kind === 'queued'
  )
}

export function createServerMessageQueue(
  options: ServerMessageQueueOptions,
): ServerMessageQueueController {
  let callbacks: Parameters<ServerMessageQueueController['updateCallbacks']>[0] = options
  let serverInputs: readonly ConversationRunInput[] = []
  let latestListRequest = 0
  let visibilityVersion = 0
  let queuePaused = false
  let lastOperation: QueueOperationState = { kind: 'idle' }
  let reconciliationError: string | null = null
  let rejectedSubmission: ServerMessageQueueSnapshot['rejectedSubmission'] = null
  let snapshot: ServerMessageQueueSnapshot = {
    queuePaused,
    items: serverInputs,
    lastOperation,
    reconciliationError,
    rejectedSubmission,
  }
  const claimedRuns = createClaimedRunTracker((runId) => callbacks.onClaimedRun(runId))
  const listeners = new Set<() => void>()

  const emit = (): void => {
    snapshot = {
      queuePaused,
      items: serverInputs,
      lastOperation,
      reconciliationError,
      rejectedSubmission,
    }
    for (const listener of listeners) listener()
  }
  const setOperation = (operation: QueueOperationState): void => {
    lastOperation = operation
    emit()
  }
  const recordAcceptance = (requestId: string, receipt: QueueRunStartAcceptance) => {
    setOperation(claimedRuns.recordAccepted(receipt, requestId))
  }
  const failUnknownInput = (inputId: string): void => {
    setOperation({ kind: 'failed', requestId: inputId, message: `Unknown queue item ${inputId}` })
  }
  const unsupported = (requestId: string) =>
    setOperation({ kind: 'failed', requestId, message: 'CONVERSATION_GATE_UNSUPPORTED_FIELD' })
  const applyInputs = (inputs: readonly ConversationRunInput[]): void => {
    const binding = options.binding
    serverInputs = binding
      ? inputs.map((row) => ({
          ...row,
          protected_text_actions:
            row.protected_text_actions?.filter((action) => binding.actions.includes(action)) ?? [],
        }))
      : inputs
    const pending = serverInputs.filter((input) => input.status === 'pending')
    adapter.items = pending.filter((input) => input.priority < 100).map(queueItemFromInput)
    adapter.steerItems = pending.filter((input) => input.priority >= 100).map(queueItemFromInput)
    lastOperation = claimedRuns.observeInputs(serverInputs, lastOperation)
    emit()
  }
  const clearIfRefused = (error: unknown, reading = false): boolean => {
    if (
      !(error instanceof ApiError) ||
      (!conversationAccessDenied(error) &&
        !(error.status === 409 && error.code === 'MOLDY_CONTEXT_CHANGED') &&
        !((reading || error.status >= 500) && conversationGateFailure(error.code)))
    )
      return false
    ++visibilityVersion
    ++latestListRequest
    rejectedSubmission = null
    reconciliationError = null
    lastOperation = { kind: 'failed', message: errorMessage(error) }
    applyInputs([])
    return true
  }
  const applyList = (list: ConversationRunInputList): void => {
    queuePaused = list.queue_paused
    reconciliationError = null
    applyInputs(list.items)
  }
  const readList = async (): Promise<ConversationRunInput | null> => {
    const version = ++latestListRequest
    const operation = lastOperation
    const resolving = operation.kind === 'reconciling'
    let inputId: string | null | undefined
    let list: ConversationRunInputList
    try {
      inputId =
        resolving && callbacks.resolveRequestInputId
          ? await callbacks.resolveRequestInputId(operation.requestId)
          : undefined
      list = await options.api.list(options.conversationId)
    } catch (error) {
      if (version === latestListRequest) clearIfRefused(error, true)
      throw error
    }
    let accepted: ConversationRunInput | undefined
    if (resolving) {
      accepted = list.items.find((row) =>
        inputId === undefined ? row.client_request_id === operation.requestId : row.id === inputId,
      )
      if (inputId && !accepted) throw new Error('The accepted queue row is not visible yet')
      if (lastOperation === operation && version === latestListRequest) {
        const reconciled = reconciledQueueOperation(operation, accepted)
        if (reconciled.accepted) rejectedSubmission = null
        lastOperation = reconciled.operation
      }
    }
    if (version === latestListRequest) applyList(list)
    return accepted ?? null
  }
  const submit = async (
    message: AppendMessage,
    strategy: 'enqueue' | 'interrupt',
    requestId = callbacks.createRequestId(),
  ): Promise<void> => {
    const version = visibilityVersion
    setOperation({ kind: 'sending', requestId })
    try {
      const accepted = await callbacks.submit(message, { strategy, requestId })
      if (version !== visibilityVersion) return
      rejectedSubmission = null
      recordAcceptance(requestId, accepted)
      try {
        await readList()
      } catch (error) {
        reconciliationError = errorMessage(error)
        emit()
      }
    } catch (error) {
      if (version !== visibilityVersion) return
      if (clearIfRefused(error)) return
      const gate = error instanceof ApiError && conversationGateFailure(error.code)
      if (gate) {
        rejectedSubmission = null
        setOperation({ kind: 'failed', requestId, message: gate.code })
        return
      }
      if (
        isConnectionRequiredFailure(error) ||
        (error instanceof ApiError &&
          error.status === 409 &&
          error.code === 'MOLDY_LINK_REQUIRED' &&
          Number.isInteger(error.details?.position))
      ) {
        rejectedSubmission = null
        setOperation({ kind: 'failed', requestId, message: CONNECTION_REQUIRED_OPERATION })
        return
      }
      rejectedSubmission = { message, strategy }
      const failureMessage = errorMessage(error)
      lastOperation = { kind: 'reconciling', requestId }
      try {
        await readList()
        if (snapshot.lastOperation.kind === 'failed') {
          lastOperation = { kind: 'failed', requestId, message: failureMessage }
          emit()
        }
      } catch (reconciliationFailure) {
        reconciliationError = errorMessage(reconciliationFailure)
        emit()
      }
    }
  }
  const mutate = async (
    operation: () => Promise<ConversationRunInput>,
    inputId?: string,
  ): Promise<void> => {
    const version = visibilityVersion
    try {
      const result = await operation()
      if (version !== visibilityVersion) return
      if (result.conversation_id !== options.conversationId || (inputId && result.id !== inputId))
        throw new Error('Unexpected queue receipt')
      ++latestListRequest
      applyInputs(replaceInput(serverInputs, result))
    } catch (error) {
      if (
        version === visibilityVersion &&
        error instanceof ApiError &&
        [404, 409].includes(error.status)
      )
        void options.binding?.refresh()
      if (version !== visibilityVersion || clearIfRefused(error)) return
      if (!(error instanceof ApiError) || error.status === 409 || error.status >= 500) {
        await controller.refresh()
      }
      setOperation({
        kind: 'failed',
        ...(inputId ? { requestId: inputId } : {}),
        message: errorMessage(error),
      })
    }
  }

  const adapter: ExternalThreadQueueAdapter = {
    items: [],
    steerItems: [],
    enqueue: (message) => void controller.enqueue(message),
    steer: (message) => void controller.steer(message),
    move: (inputId, placement) => void controller.move(inputId, placement),
    edit: (inputId, message) => void controller.edit(inputId, message),
    remove: (inputId) => void controller.remove(inputId),
  }

  const controller: ServerMessageQueueController = {
    adapter,
    updateCallbacks: (nextCallbacks) => {
      callbacks = nextCallbacks
    },
    enqueue: (message, requestId) => submit(message, 'enqueue', requestId),
    steer: (message, requestId) => submit(message, 'interrupt', requestId),
    edit: async (inputId, message) => {
      const input = serverInputs.find((item) => item.id === inputId && item.status === 'pending')
      if (!input) {
        failUnknownInput(inputId)
        return
      }
      if (input.protected_text_actions && !input.protected_text_actions.includes('queue_edit')) {
        unsupported(inputId)
        return
      }
      await mutate(
        () =>
          options.api.edit(options.conversationId, inputId, {
            ...(input.protected_text_actions?.includes('queue_edit')
              ? { actionId: crypto.randomUUID() }
              : {}),
            ...(options.binding ? { main: options.binding.main } : {}),
            expectedRevision: input.revision,
            input: editableInputFromMessage(message, input.input_payload, input.resource_context),
          }),
        inputId,
      )
    },
    move: async (inputId, placement) => {
      const pending = serverInputs.filter((input) => input.status === 'pending')
      const input = pending.find((item) => item.id === inputId)
      if (!input) {
        failUnknownInput(inputId)
        return
      }
      if (placement.lane === 'steer') {
        if (
          input.protected_text_actions &&
          (!input.protected_text_actions.includes('promote') ||
            input.expected_predecessor_run_id === undefined)
        ) {
          unsupported(inputId)
          return
        }
        await mutate(
          () =>
            input.protected_text_actions?.includes('promote') &&
            input.expected_predecessor_run_id !== undefined
              ? options.api.promote(options.conversationId, inputId, input.revision, undefined, {
                  actionId: crypto.randomUUID(),
                  ...(options.binding ? { main: options.binding.main } : {}),
                  expectedPredecessorRunId: input.expected_predecessor_run_id,
                })
              : options.api.promote(options.conversationId, inputId, input.revision),
          inputId,
        )
        return
      }
      const version = visibilityVersion
      try {
        const reordered = reorderedInputs(pending, inputId, placement)
        const result = await options.api.reorder(
          options.conversationId,
          reordered.map((item) => ({ id: item.id, revision: item.revision })),
        )
        if (version !== visibilityVersion) return
        ++latestListRequest
        applyInputs([...serverInputs.filter((item) => item.status !== 'pending'), ...result])
      } catch (error) {
        if (version !== visibilityVersion || clearIfRefused(error)) return
        await controller.refresh()
        setOperation({
          kind: 'failed',
          requestId: inputId,
          message: errorMessage(error),
        })
      }
    },
    remove: async (inputId) => {
      const input = serverInputs.find((item) => item.id === inputId && item.status === 'pending')
      if (!input) {
        failUnknownInput(inputId)
        return
      }
      await mutate(
        () => options.api.remove(options.conversationId, inputId, input.revision),
        inputId,
      )
    },
    refresh: async () => {
      try {
        await readList()
      } catch (error) {
        reconciliationError = errorMessage(error)
        emit()
      }
    },
    recordAcceptance,
    reconcileRequest: async (requestId) => {
      setOperation({ kind: 'reconciling', requestId })
      return readList()
    },
    dismissRejectedSubmission: () => {
      rejectedSubmission = null
      if (lastOperation.kind === 'failed') lastOperation = { kind: 'idle' }
      emit()
    },
    resume: async () => {
      const version = visibilityVersion
      try {
        const list = await options.api.resume(options.conversationId)
        if (version !== visibilityVersion) return
        ++latestListRequest
        applyList(list)
      } catch (error) {
        if (version !== visibilityVersion || clearIfRefused(error, true)) return
        setOperation({ kind: 'failed', message: errorMessage(error) })
      }
    },
    getSnapshot: () => snapshot,
    subscribe: (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
  }
  return controller
}
