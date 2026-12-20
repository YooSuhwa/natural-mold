'use client'

import { MainConversation, useMainBinding } from '@/lib/ag-ui/main-conversation'
import { createContext, useContext, useEffect, useRef, useState } from 'react'
import {
  useAui,
  useAuiState,
  type Attachment,
  type AttachmentAdapter,
  type CompleteAttachment,
} from '@assistant-ui/react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  conversationRunInputsApi,
  type ConversationRunInput,
} from '@/lib/api/conversation-run-inputs'
import { conversationRunsApi } from '@/lib/api/conversation-runs'
import {
  conversationRunSteersApi,
  RUN_STEER_PAGE_SIZE,
  type RunSteerReceipt,
  type RunSteerRequest,
} from '@/lib/api/conversation-run-steers'
import { ApiError } from '@/lib/api/errors'
import { conversationAccessDenied } from '@/lib/chat-runs/conversation-access'
import { conversationGateFailureFromError } from '@/lib/chat-runs/conversation-gate-error'
import {
  resourceContextMetadata,
  resourceContextReferenceKey,
  type ResourceContextReference,
} from '@/lib/chat/context/resource-context'
import { useOptionalServerMessageQueueController } from '@/lib/chat/message-queue/server-message-queue-context'
import { conversationRunKeys } from '@/lib/hooks/use-conversation-runs'
import {
  CHAT_STEER,
  featureSettingKeys,
  useFeatureEnabled,
  useSteerAttachmentsEnabled,
} from '@/lib/hooks/use-feature-settings'
import { conversationQueryKeys } from '@/lib/query-keys/conversations'
import { clearRefusedReads, readPrivatePage } from './private-conversation-read'

export interface ChatSteerTarget {
  readonly activeRunId?: string | null
  readonly approvalRunId?: string | null
}
export const ChatSteerTargetContext = createContext<ChatSteerTarget | undefined>(undefined)

const REFRESH_MS = 1500
export const MAX_STEER_CHARS = 12_000
export const MAX_STEER_ATTACHMENTS = 10

export function isUserSteer(receipt: Pick<RunSteerReceipt, 'source'>): boolean {
  return (receipt.source ?? 'user_steer') === 'user_steer'
}

export function useApplyQueuedInstruction() {
  const binding = useContext(MainConversation)
  const client = useQueryClient()
  return async (item: ConversationRunInput, runId: string) => {
    try {
      if (
        (binding &&
          (binding.executionId !== item.conversation_id ||
            !binding.actions.includes('apply') ||
            !item.protected_text_actions?.includes('apply'))) ||
        (item.protected_text_actions && !item.protected_text_actions.includes('apply'))
      ) {
        throw new ApiError(422, 'CONVERSATION_GATE_UNSUPPORTED_FIELD', 'Unsupported operation')
      }
      if (item.protected_text_actions?.includes('apply')) {
        await conversationRunInputsApi.promote(
          item.conversation_id,
          item.id,
          item.revision,
          runId,
          { actionId: crypto.randomUUID(), ...(binding ? { main: binding.main } : {}) },
        )
      } else {
        await conversationRunInputsApi.promote(item.conversation_id, item.id, item.revision, runId)
      }
    } catch (error) {
      if (error instanceof ApiError && [404, 409].includes(error.status)) void binding?.refresh()
      clearRefusedReads(client, item.conversation_id, error)
      if (error instanceof ApiError && error.code === 'STEER_ATTACHMENTS_DISABLED') {
        void client.invalidateQueries({ queryKey: featureSettingKeys.mine })
        return 'attachmentsDisabled'
      }
      throw error
    }
    await client.invalidateQueries({ queryKey: conversationQueryKeys.steers(item.conversation_id) })
    return 'applied'
  }
}

export function useRunSteerHistory(conversationId: string) {
  const client = useQueryClient()
  const isRunning = useAuiState((state) => state.thread.isRunning)
  const steerAllowed = useFeatureEnabled(CHAT_STEER)
  const [cursors, setCursors] = useState<readonly number[]>([])
  const before = cursors.at(-1)
  const latest = before === undefined
  const history = useQuery({
    queryKey: latest
      ? conversationQueryKeys.steers(conversationId)
      : conversationQueryKeys.steersBefore(conversationId, before),
    queryFn: ({ signal, queryKey }) =>
      readPrivatePage(client, conversationId, queryKey, signal, () =>
        latest
          ? conversationRunSteersApi.list(conversationId, signal)
          : conversationRunSteersApi.listBefore(conversationId, before, signal),
      ),
    staleTime: 0,
    select: (rows) => Array.from(new Map(rows.map((row) => [row.id, row])).values()),
    refetchInterval: (query) =>
      query.state.data?.some((row) => row.status === 'pending' || row.status === 'held')
        ? REFRESH_MS
        : latest && isRunning && steerAllowed
          ? 10_000
          : false,
    refetchOnWindowFocus: true,
    retry: false,
  })
  const inaccessible = conversationAccessDenied(history.error)
  const queue = useOptionalServerMessageQueueController()
  const queuedInputs =
    latest && !inaccessible
      ? history.data
          ?.filter((item) => item.status === 'queued')
          .map((item) => item.queued_input_id)
          .join(',')
      : undefined
  useEffect(() => {
    if (queuedInputs) void queue?.refresh()
  }, [queue, queuedInputs])
  const oldest = history.data?.[0]?.sequence
  const hasOlder =
    oldest !== undefined && oldest > 1 && (history.data?.length ?? 0) >= RUN_STEER_PAGE_SIZE
  const older = () => {
    if (hasOlder) setCursors([...cursors, oldest])
  }
  const newer = () => setCursors(cursors.slice(0, -1))
  const recent = () => setCursors([])
  return { history, inaccessible, hasOlder, older, newer, recent, pageDepth: cursors.length }
}

function isAmbiguous(error: unknown): boolean {
  if (conversationGateFailureFromError(error)) return false
  return !(error instanceof ApiError) || error.status >= 500 || error.status === 408
}

class SteerUploadError extends Error {
  constructor(cause: unknown) {
    super('Could not upload an attachment for the instruction', { cause })
    this.name = 'SteerUploadError'
  }
}

const isComplete = (attachment: Attachment): attachment is CompleteAttachment =>
  attachment.status.type === 'complete'

interface SteerDraft {
  readonly runId: string
  readonly text: string
  readonly requestId: string
  readonly attachments: readonly Attachment[]
  readonly references: readonly ResourceContextReference[]
}

const attachmentsKey = (attachments: readonly Pick<Attachment, 'id'>[]) =>
  attachments.map((attachment) => attachment.id).join('\u0000')
const referencesKey = (references: readonly ResourceContextReference[]) =>
  references.map(resourceContextReferenceKey).join('\u0000')

type AttachmentReadiness = 'none' | 'ready' | 'not-ready'

export interface RunSteerSubmissionOptions {
  readonly attachmentAdapter?: AttachmentAdapter
  readonly clearReferences?: () => void
}

export function useRunSteerSubmission(
  conversationId: string,
  references: readonly ResourceContextReference[],
  enabled = true,
  approvalRunId?: string | null,
  { attachmentAdapter, clearReferences }: RunSteerSubmissionOptions = {},
) {
  const aui = useAui()
  const client = useQueryClient()
  const binding = useMainBinding(conversationId)
  const canSend = enabled && (!binding || binding.actions.includes('steer'))
  const extrasAllowed = useSteerAttachmentsEnabled() && !binding
  const isRunning = useAuiState((state) => state.thread.isRunning)
  const draft = useAuiState((state) => state.composer.text)
  const attachmentCount = useAuiState((state) => state.composer.attachments.length)
  const attachmentIds = useAuiState((state) => attachmentsKey(state.composer.attachments))
  const readiness = useAuiState((state): AttachmentReadiness => {
    const { attachments } = state.composer
    if (!attachments.length) return 'none'
    const sendable = attachments.every(
      (attachment) =>
        isComplete(attachment) ||
        (attachment.status.type === 'requires-action' && Boolean(attachmentAdapter)),
    )
    return sendable ? 'ready' : 'not-ready'
  })
  const hasDraft = draft.trim().length > 0
  const active = useQuery({
    queryKey: conversationRunKeys.active(conversationId),
    queryFn: () => conversationRunsApi.active(conversationId),
    staleTime: 0,
    enabled: enabled && isRunning && hasDraft,
    refetchInterval: enabled && isRunning && hasDraft ? REFRESH_MS : false,
    retry: false,
  })
  const busy = useRef(false)
  const mounted = useRef(false)
  const uploads = useRef(new Map<string, Promise<readonly string[]>>())
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])
  const receiptKey = conversationQueryKeys.steers(conversationId)

  function uploadIds(steer: SteerDraft): Promise<readonly string[]> {
    if (!steer.attachments.length) return Promise.resolve([])
    const cached = uploads.current.get(steer.requestId)
    if (cached) return cached
    const pending = Promise.all(
      steer.attachments.map(async (attachment) => {
        if (isComplete(attachment)) return attachment.id
        if (!attachmentAdapter || attachment.status.type !== 'requires-action') {
          throw new Error('Attachment is not ready for upload')
        }
        return (await attachmentAdapter.send(attachment)).id
      }),
    ).catch((error: unknown) => {
      uploads.current.delete(steer.requestId)
      throw new SteerUploadError(error)
    })
    uploads.current.set(steer.requestId, pending)
    return pending
  }

  const submit = useMutation({
    mutationFn: async (steer: SteerDraft) => {
      const ids = await uploadIds(steer)
      const request: RunSteerRequest = {
        ...(binding ? { main: binding.main } : {}),
        runId: steer.runId,
        text: steer.text,
        requestId: steer.requestId,
        ...(ids.length ? { attachmentIds: ids } : {}),
        ...(steer.references.length
          ? { resourceContext: resourceContextMetadata(steer.references).resource_context }
          : {}),
      }
      try {
        return await conversationRunSteersApi.submit(conversationId, request)
      } catch (error) {
        if (isAmbiguous(error)) {
          const rows = await conversationRunSteersApi
            .list(conversationId)
            .catch((failure: unknown) => {
              clearRefusedReads(client, conversationId, failure)
              if (conversationAccessDenied(failure)) throw failure
              return []
            })
          const received = rows.find((row) => row.client_request_id === request.requestId)
          if (
            received &&
            received.conversation_id === conversationId &&
            received.run_id === request.runId
          )
            return received
        }
        throw error
      }
    },
    onSuccess: async (row, steer) => {
      uploads.current.delete(steer.requestId)
      if (!mounted.current) return
      await client.cancelQueries({ queryKey: receiptKey, exact: true })
      if (!mounted.current) return
      client.setQueryData<RunSteerReceipt[]>(receiptKey, (rows = []) => {
        const existing = rows.find((item) => item.id === row.id)
        if (existing && existing.status !== 'pending') return rows
        return [...rows.filter((item) => item.id !== row.id), row]
          .sort((a, b) => a.sequence - b.sequence)
          .slice(-RUN_STEER_PAGE_SIZE)
      })
      void client.invalidateQueries({ queryKey: receiptKey, exact: true })
      const composer = aui.composer.getState()
      if (composer.text === steer.text) aui.composer.setText('')
      if (
        steer.attachments.length &&
        attachmentsKey(composer.attachments) === attachmentsKey(steer.attachments)
      ) {
        void aui.composer.clearAttachments()
      }
      if (
        steer.references.length &&
        referencesKey(references) === referencesKey(steer.references)
      ) {
        clearReferences?.()
      }
    },
    onError: (error) => {
      if (error instanceof ApiError && [404, 409].includes(error.status)) void binding?.refresh()
      clearRefusedReads(client, conversationId, error)
      if (!mounted.current) return
      void client.invalidateQueries({ queryKey: conversationRunKeys.active(conversationId) })
      void client.invalidateQueries({ queryKey: receiptKey })
      if (error instanceof ApiError && error.code === 'STEER_ATTACHMENTS_DISABLED') {
        void client.invalidateQueries({ queryKey: featureSettingKeys.mine })
      }
    },
    onSettled: () => {
      busy.current = false
    },
  })
  const activeRun = active.isError ? undefined : active.data
  const canSteer =
    activeRun?.conversation_id === conversationId &&
    activeRun.steer_enabled !== false &&
    !activeRun.cancel_requested_at &&
    (activeRun.status === 'running' || activeRun.status === 'queued')
  const referenceIds = referencesKey(references)
  const sameDraft = (steer: SteerDraft) =>
    steer.text === draft &&
    attachmentsKey(steer.attachments) === attachmentIds &&
    referencesKey(steer.references) === referenceIds
  const retryOriginal = submit.isError && isAmbiguous(submit.error) && sameDraft(submit.variables)

  const hasExtras = attachmentCount > 0 || references.length > 0
  const textOnly = !hasExtras || extrasAllowed
  const attachmentsNotReady = textOnly && readiness === 'not-ready'
  const tooManyAttachments = textOnly && attachmentCount > MAX_STEER_ATTACHMENTS
  const overLimit = Array.from(draft.trim()).length > MAX_STEER_CHARS
  const disabled =
    !canSend ||
    (!retryOriginal && !approvalRunId && (!isRunning || !canSteer)) ||
    submit.isPending ||
    !textOnly ||
    attachmentsNotReady ||
    tooManyAttachments ||
    !draft.trim() ||
    overLimit
  function send(): void {
    if (disabled || busy.current) return
    const retry = retryOriginal ? submit.variables : null
    const targetRunId = retry?.runId ?? approvalRunId ?? (canSteer ? activeRun?.id : undefined)
    if (!targetRunId) return
    const next: SteerDraft = retry ?? {
      runId: targetRunId,
      text: draft,
      requestId: crypto.randomUUID(),
      attachments: aui.composer.getState().attachments,
      references,
    }
    busy.current = true
    submit.mutate(next)
  }
  const error = submit.error
  const errorMessage =
    !submit.isError || !sameDraft(submit.variables)
      ? null
      : error instanceof SteerUploadError
        ? 'uploadFailed'
        : error instanceof ApiError && error.code === 'STEER_ATTACHMENTS_DISABLED'
          ? 'attachmentsDisabled'
          : error instanceof ApiError && error.code === 'STEER_APPROVAL_PENDING'
            ? 'approvalPending'
            : conversationAccessDenied(error)
              ? 'unavailable'
              : error instanceof ApiError && error.code === 'STEER_RUN_INACTIVE'
                ? 'inactive'
                : 'failed'
  return {
    send,
    disabled,
    ready: !disabled,
    held: Boolean(approvalRunId),
    submitting: submit.isPending,
    visible: canSend && (isRunning || Boolean(approvalRunId) || retryOriginal),
    retryOriginal,
    textOnly,
    attachmentsNotReady,
    tooManyAttachments,
    overLimit,
    gateNotice: errorMessage ? conversationGateFailureFromError(error)?.notice : undefined,
    errorMessage,
  } as const
}
