'use client'

import { createContext, useEffect, useRef, useState } from 'react'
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

export interface ChatSteerTarget {
  readonly activeRunId?: string | null
  readonly approvalRunId?: string | null
}
export const ChatSteerTargetContext = createContext<ChatSteerTarget | undefined>(undefined)

const REFRESH_MS = 1500
export const MAX_STEER_CHARS = 12_000
/** The server takes at most this many uploads with one instruction. */
export const MAX_STEER_ATTACHMENTS = 10

/** The user's own supplement; a receipt without a source predates agent input. */
export function isUserSteer(receipt: Pick<RunSteerReceipt, 'source'>): boolean {
  return (receipt.source ?? 'user_steer') === 'user_steer'
}

export function useApplyQueuedInstruction() {
  const client = useQueryClient()
  return async (item: ConversationRunInput, runId: string) => {
    try {
      await conversationRunInputsApi.promote(item.conversation_id, item.id, item.revision, runId)
    } catch (error) {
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
  const isRunning = useAuiState((state) => state.thread.isRunning)
  const steerAllowed = useFeatureEnabled(CHAT_STEER)
  const [cursors, setCursors] = useState<readonly number[]>([])
  const before = cursors.at(-1)
  const latest = before === undefined
  const history = useQuery({
    queryKey: latest
      ? conversationQueryKeys.steers(conversationId)
      : conversationQueryKeys.steersBefore(conversationId, before),
    queryFn: ({ signal }) =>
      latest
        ? conversationRunSteersApi.list(conversationId, signal)
        : conversationRunSteersApi.listBefore(conversationId, before, signal),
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
  const inaccessible =
    history.error instanceof ApiError && [401, 403, 404].includes(history.error.status)
  const queue = useOptionalServerMessageQueueController()
  const queuedInputs =
    latest && !inaccessible
      ? history.data
          ?.filter((item) => item.status === 'queued')
          .map((item) => item.queued_input_id)
          .join(',')
      : undefined
  useEffect(() => {
    // Without a manually queued turn, the existing queue observer is idle.
    // Refresh it once when a rolled instruction becomes a real queue entry.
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
  return !(error instanceof ApiError) || error.status >= 500 || error.status === 408
}

/** A selected file could not be uploaded, so the instruction never reached the server. */
class SteerUploadError extends Error {
  constructor(cause: unknown) {
    super('Could not upload an attachment for the instruction', { cause })
    this.name = 'SteerUploadError'
  }
}

const isComplete = (attachment: Attachment): attachment is CompleteAttachment =>
  attachment.status.type === 'complete'

/** What the user pressed "지금 반영" on; a retry sends exactly this again. */
interface SteerDraft {
  readonly runId: string
  readonly text: string
  readonly requestId: string
  /** The composer's attachments at that moment (local IDs until uploaded). */
  readonly attachments: readonly Attachment[]
  readonly references: readonly ResourceContextReference[]
}

const attachmentsKey = (attachments: readonly Pick<Attachment, 'id'>[]) =>
  attachments.map((attachment) => attachment.id).join('\u0000')
const referencesKey = (references: readonly ResourceContextReference[]) =>
  references.map(resourceContextReferenceKey).join('\u0000')

type AttachmentReadiness = 'none' | 'ready' | 'not-ready'

export interface RunSteerSubmissionOptions {
  /** Uploads a selected file that is not uploaded yet, as the queued send does. */
  readonly attachmentAdapter?: AttachmentAdapter
  /** Clears the selected references once they reached the run. */
  readonly clearReferences?: () => void
}

/**
 * Sending the composer's draft to the run that is working now. `enabled` is false where the
 * feature is off or there is no conversation yet; `ready` says the draft can go right now.
 * Attachments and references go along only where the installation allows it; elsewhere
 * `textOnly` is false while the draft has any.
 */
export function useRunSteerSubmission(
  conversationId: string,
  references: readonly ResourceContextReference[],
  enabled = true,
  approvalRunId?: string | null,
  { attachmentAdapter, clearReferences }: RunSteerSubmissionOptions = {},
) {
  const aui = useAui()
  const client = useQueryClient()
  const extrasAllowed = useSteerAttachmentsEnabled()
  const isRunning = useAuiState((state) => state.thread.isRunning)
  const draft = useAuiState((state) => state.composer.text)
  const attachmentCount = useAuiState((state) => state.composer.attachments.length)
  const attachmentIds = useAuiState((state) => attachmentsKey(state.composer.attachments))
  // Uploaded ones go by their upload ID; a file still waiting for upload is uploaded on
  // press when the runtime can. One that is uploading or failed keeps the draft here.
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
    enabled: enabled && isRunning && hasDraft,
    refetchInterval: enabled && isRunning && hasDraft ? REFRESH_MS : false,
    retry: false,
  })
  const busy = useRef(false)
  const mounted = useRef(false)
  // A retry of the same request reuses the uploads of its first attempt.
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
        // A lost HTTP response can still have a committed receipt. A retry
        // must identify the same request and the same original run.
        if (isAmbiguous(error)) {
          const rows = await conversationRunSteersApi.list(conversationId).catch(() => [])
          // A held instruction moves to the run that resumes the one it was sent to.
          const received = rows.find((row) => row.client_request_id === request.requestId)
          if (received) return received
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
      // Only what went with the instruction is cleared; a newer draft stays.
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
      if (!mounted.current) return
      void client.invalidateQueries({ queryKey: conversationRunKeys.active(conversationId) })
      void client.invalidateQueries({ queryKey: receiptKey })
      // The installation stopped taking attachments: show the text-only rule again.
      if (error instanceof ApiError && error.code === 'STEER_ATTACHMENTS_DISABLED') {
        void client.invalidateQueries({ queryKey: featureSettingKeys.mine })
      }
    },
    onSettled: () => {
      busy.current = false
    },
  })
  const activeRun = active.data
  // A running resume retains the resolved interrupt ID. Pending approvals are
  // checked by the admission endpoint under the conversation lock.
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
    !enabled ||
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
            : error instanceof ApiError && error.status === 404
              ? 'unavailable'
              : error instanceof ApiError && error.code === 'STEER_RUN_INACTIVE'
                ? 'inactive'
                : 'failed'
  return {
    send,
    disabled,
    ready: !disabled,
    submitting: submit.isPending,
    visible: enabled && (isRunning || Boolean(approvalRunId) || retryOriginal),
    retryOriginal,
    textOnly,
    attachmentsNotReady,
    tooManyAttachments,
    overLimit,
    errorMessage,
  } as const
}
