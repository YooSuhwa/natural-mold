import {
  enforceOutgoingInput,
  HttpAgent,
  runHttpRequest,
  transformHttpEventStream,
  type AgentStateMutation,
  type AgentSubscriber,
} from '@ag-ui/client'
import type { BaseEvent, RunAgentInput } from '@ag-ui/core'
import { TokenUsageSchema } from '@ag-ui/core/schemas'
import { catchError, defer, EMPTY, filter, map, switchMap } from 'rxjs'
import { z } from 'zod'
import { announceLinkRequired } from './moldy-link-required'
import { apiFetchResponse } from '@/lib/api/client'
import { conversationRunInputsApi } from '@/lib/api/conversation-run-inputs'
import { ApiError, readApiErrorBody } from '@/lib/api/errors'
import {
  conversationGateFailure,
  KEYS_UNAVAILABLE,
  type ConversationGateNotice,
} from '@/lib/chat-runs/conversation-gate-error'
import { announceIfAgentNotReady } from '@/lib/chat/agent-not-ready-signal'
import { parseConnectionDetails } from '@/lib/chat/connection-requirement'
import {
  announceConnectionCommandAccepted,
  announceConnectionRequired,
  connectionCommandOf,
  connectionRequiredQueueError,
  isConnectionRequiredFailure,
  type ConnectionCommand,
} from '@/lib/chat/connection-required-signal'
import { announceConnectionWait, parseConnectionWaitStart } from '@/lib/chat/connection-wait'
import type { ResourceContextReference } from '@/lib/chat/context/resource-context'
import type { QueueRunStartAcceptance } from '@/lib/chat/message-queue/server-message-queue-contract'
import { queueInputText } from '@/lib/chat/message-queue/queue-message-projection'
import {
  anySignal,
  currentOrgScope,
  isOrgScopeCurrent,
  signalForOrgScope,
  type OrgScopeToken,
} from '@/lib/org-scope/org-scope-signal'
import type { BudgetRecovery } from '@/lib/types/usage'
import { quotaStop, parseWireChatSnapshot, type WireChatSnapshot } from './chat-history-types'
import { parseHistoryPage } from './chat-history-page'
import {
  initialChatRunId,
  moldyCommandInput,
  type MainContext,
  type MoldyRunOptions,
} from './moldy-agent-input'
import { composerCommandId, digitFreeId } from './web-command-id'
import {
  QUEUE_RECEIPT_MEDIA_TYPE,
  readAcceptance,
  type MoldyAgUiAcceptance,
} from './moldy-agent-receipt'

export type { MoldyAgUiAcceptance }

const gateUsage = TokenUsageSchema.omit({ model: true, provider: true }).strip().array()
const interruptedRead = z.object({ moldy: z.object({ readInterrupted: z.literal(true) }) })

function messageText(message: RunAgentInput['messages'][number]): string {
  if (message.role !== 'user') return ''
  return typeof message.content === 'string'
    ? message.content
    : message.content.flatMap((part) => (part.type === 'text' ? [part.text] : [])).join('\n')
}

export interface LocalSendFailure {
  readonly id: string
  readonly reason: 'credential' | 'connection' | 'keys'
  readonly text: string
  readonly retry: () => Promise<void>
}
export interface MoldyAgUiAgentOptions {
  readonly main?: MainContext
  readonly accessRevision?: () => string | undefined
  readonly onAccessConflict?: (errorCode: string, text?: string) => void
  readonly onMainConflict?: (text: string) => void
  readonly onMainBlocked?: (text: string, reason?: 'quota') => void
  readonly onBranchConflict?: () => void
  readonly onSendFailure?: (failure: LocalSendFailure) => void
  readonly gateNotice?: (notice: ConversationGateNotice) => string
  readonly workflowDraftRevision?: () => number | undefined
  readonly conversationId: string
  readonly onQuotaDenied?: (stop: BudgetRecovery) => void
  readonly onBeforeSubmit?: () => void
  readonly onAccepted?: (receipt: MoldyAgUiAcceptance & { readonly branched?: boolean }) => void
  readonly onConnectionWaitAccepted?: () => void
  readonly onRunClaimed?: (binding: { publicRunId: string; physicalRunId: string }) => void
  readonly onPublicEvent?: (
    event: BaseEvent,
    context: { source: 'run' | 'attach'; runId: string },
  ) => void
}

const privateHeader = 'X-Moldy-Private-Inputs'

function approving(value: unknown): boolean {
  return (
    !!value &&
    typeof value === 'object' &&
    'decisions' in value &&
    Array.isArray(value.decisions) &&
    value.decisions.some(
      (item: unknown) =>
        !!item && typeof item === 'object' && 'type' in item && item.type === 'approve',
    )
  )
}

interface ConversationSession {
  tickets: { value: string; expires: number }[]
  options: MoldyAgUiAgentOptions
  path: string
  scope: OrgScopeToken
  lifetime: AbortController
  document: AbortController
  selection: string | null | undefined
  generation: number
  pendingPrimary?: Reader
  localInput?: {
    policyVersion: () => string | null | undefined
    replace: (
      id: string,
      text: string,
      outputPolicyVersion?: string | null,
      attachmentIds?: readonly string[],
    ) => void
  }
}

interface Reader {
  readonly runId: string
  readonly source: 'run' | 'attach'
  readonly signal: AbortSignal
  claimRead?: AbortController
  terminal?: boolean
  displayRead?: AbortController
}

interface QueuedMessage {
  readonly id: string
  readonly text: string
  readonly attachmentIds: readonly string[]
  readonly composerRefs?: MoldyRunOptions['composerRefs']
  readonly resourceContext?: { readonly resources: readonly ResourceContextReference[] }
}

type RuntimeParameters = Parameters<HttpAgent['runAgent']>[0]

export class MoldyAgUiAgent extends HttpAgent {
  private session: ConversationSession
  private reader?: Reader
  private webCommandId?: string

  constructor(options: MoldyAgUiAgentOptions) {
    const path = '/api/conversations/' + encodeURIComponent(options.conversationId) + '/ag-ui'
    super({ threadId: options.conversationId, url: path + '/runs' })
    this.session = {
      options,
      path,
      scope: currentOrgScope(),
      lifetime: new AbortController(),
      document: new AbortController(),
      selection: undefined,
      generation: 0,
      tickets: [],
    }
    this.subscribe({
      onEvent: ({ event, agent }) => {
        if (agent instanceof MoldyAgUiAgent) agent.observeEvent(event)
      },
    })
  }

  override clone(): MoldyAgUiAgent {
    const copy = super.clone() as MoldyAgUiAgent
    copy.session = this.session
    return copy
  }

  bindLocalInput(display: NonNullable<ConversationSession['localInput']>) {
    this.session.localInput = display
    return () => {
      if (this.session.localInput === display) this.session.localInput = undefined
    }
  }

  private scopeSignal(input?: AbortSignal | null) {
    const { document, lifetime, scope, path } = this.session
    const signals = [document.signal, lifetime.signal]
    if (input) signals.push(input)
    const local = anySignal(signals)
    return signalForOrgScope(scope, path, local) ?? local
  }

  private async request(
    path: string,
    init: RequestInit,
    connection?: ConnectionCommand | null,
  ): Promise<Response> {
    const { options } = this.session
    const signal = this.scopeSignal(init.signal)
    signal.throwIfAborted()
    const send = () => apiFetchResponse(path, { ...init, signal, cache: 'no-store' })
    let response: Response
    try {
      response = await send()
    } catch (error) {
      signal.throwIfAborted()
      if (init.method !== 'POST' || !(error instanceof TypeError)) throw error
      response = await send()
    }
    if (signal.aborted) {
      void response.body?.cancel().catch(() => {})
      signal.throwIfAborted()
    }
    if (!response.ok) {
      await announceIfAgentNotReady(response, { conversationId: options.conversationId })
      const { code, message, details } = await readApiErrorBody(response, {
        fallbackCode: 'UNKNOWN_ERROR',
      })
      if (connection && details) {
        announceConnectionRequired({
          conversationId: options.conversationId,
          requirements: parseConnectionDetails(details),
          command: connection,
          status: response.status,
          code,
        })
      }
      const gate = conversationGateFailure(code)
      if (gate) {
        throw new ApiError(
          response.status,
          gate.code,
          options.gateNotice?.(gate.notice) ?? gate.code,
          {
            retryable: details?.retryable === true,
          },
        )
      }
      throw new ApiError(
        response.status,
        code,
        message,
        details,
        response.headers.get('X-Request-Id'),
      )
    }
    return response
  }

  get documentDetached() {
    return this.session.document.signal.aborted
  }

  detachDocument() {
    this.session.tickets = []
    this.session.document.abort()
  }

  restoreDocument() {
    if (this.documentDetached) this.session.document = new AbortController()
  }

  async readSnapshot({
    runId,
    signal,
    isCurrent,
    includeDisplay,
  }: {
    runId?: string
    signal?: AbortSignal
    isCurrent?: () => boolean
    includeDisplay?: boolean
  } = {}): Promise<WireChatSnapshot> {
    const session = this.session
    const version = runId === undefined ? ++session.generation : session.generation
    const params = new URLSearchParams()
    if (runId !== undefined) params.set('runId', runId)
    if (includeDisplay) params.set('display', 'true')
    const response = await this.request(
      session.path + '/snapshot' + (params.size ? '?' + params : ''),
      {
        method: 'GET',
        signal,
      },
    )
    const snapshot = parseWireChatSnapshot(await response.json(), session.options.conversationId)
    session.lifetime.signal.throwIfAborted()
    if (!isOrgScopeCurrent(session.scope))
      throw new DOMException('Organization changed', 'AbortError')
    signal?.throwIfAborted()
    if (runId === undefined && version === session.generation && (isCurrent?.() ?? true)) {
      session.selection = snapshot.activeRunId
      this.pendingInterrupts = [...snapshot.interrupts]
    }
    return snapshot
  }

  async readTurnDelta(runId: string, afterCheckpointId: string, signal: AbortSignal) {
    const scope = this.scopeSignal(signal)
    const params = new URLSearchParams({ runId, afterCheckpointId })
    const response = await this.request(this.session.path + '/turn-delta?' + params, {
      method: 'GET',
      signal: scope,
    })
    const turn: unknown = await response.json()
    scope.throwIfAborted()
    return turn
  }

  async readHistoryPage(before: string | null, signal: AbortSignal, isCurrent: () => boolean) {
    const session = this.session
    const scope = this.scopeSignal(signal)
    const generation = before === null ? ++session.generation : session.generation
    const query = before ? '?' + new URLSearchParams({ before }) : ''
    const response = await this.request(session.path + '/history-page' + query, {
      method: 'GET',
      signal: scope,
    })
    const page = parseHistoryPage(await response.json(), session.options.conversationId)
    scope.throwIfAborted()
    if (before === null && generation === session.generation && isCurrent()) {
      session.selection = page.snapshot.activeRunId
      this.pendingInterrupts = [...page.snapshot.interrupts]
    }
    return page
  }

  private async replaceAcceptedInput(localId: string, headers: Headers) {
    const { session, reader } = this
    const display = session.localInput
    const policyVersion = headers.get('X-Moldy-Output-Policy-Version')
    if (!display || (!policyVersion && display.policyVersion() === undefined)) return
    if (policyVersion) display.replace(localId, '')
    const inputId = headers.get('X-Moldy-Input-Id')
    if (!reader || !inputId) return

    reader.displayRead = new AbortController()
    const signal = anySignal([reader.signal, reader.displayRead.signal])
    try {
      const row = await conversationRunInputsApi.readAccepted(
        session.options.conversationId,
        inputId,
        signal,
      )
      if (row && !signal.aborted && session.localInput === display)
        display.replace(localId, queueInputText(row), policyVersion, row.attachment_ids)
    } catch {}
  }

  private async submit(
    input: RunAgentInput,
    signal: AbortSignal,
    activate: boolean,
    retry?: { revision?: string; webCommandId?: string },
  ) {
    const session = this.session
    const revision = retry ? retry.revision : session.options.accessRevision?.()
    const webCommandId = retry ? retry.webCommandId : this.webCommandId
    const command = enforceOutgoingInput(
      moldyCommandInput(
        input,
        session.options.conversationId,
        session.options.workflowDraftRevision?.(),
        session.options.main,
        revision,
      ),
      { maxEntries: this.maxEnforcedEntries },
    )
    const submissionScope = signalForOrgScope(session.scope, session.path, session.lifetime.signal)
    submissionScope?.throwIfAborted()
    signal.throwIfAborted()
    if (activate) session.options.onBeforeSubmit?.()
    const localInputId =
      activate && !command.resume && !command.forwardedProps?.moldy?.operation
        ? input.messages.at(-1)?.id
        : undefined
    const display = session.localInput
    const outputPolicy = localInputId ? display?.policyVersion() : undefined
    if (localInputId && outputPolicy) display?.replace(localInputId, '')
    session.tickets = session.tickets.filter((t) => t.expires > Date.now())
    const proof = !command.resume?.length
      ? '1'
      : command.resume.some((entry) => entry.status === 'resolved' && approving(entry.payload))
        ? session.tickets.map((t) => t.value).join(',')
        : ''
    const connection = connectionCommandOf(input, command, activate)
    let response: Response
    try {
      response = await this.request(
        session.path + '/runs?connectionWait=1',
        {
          method: 'POST',
          headers: {
            Accept: activate ? 'text/event-stream' : QUEUE_RECEIPT_MEDIA_TYPE,
            ...(!command.resume
              ? { 'X-Moldy-Timezone': Intl.DateTimeFormat().resolvedOptions().timeZone }
              : {}),
            ...(proof ? { [privateHeader]: proof } : {}),
          },
          body: JSON.stringify(command),
          signal,
        },
        connection,
      )
    } catch (error) {
      if (!signal.aborted && !session.lifetime.signal.aborted && isOrgScopeCurrent(session.scope)) {
        if (
          session.options.main &&
          error instanceof ApiError &&
          error.code?.startsWith('ACCESS_')
        ) {
          const message = command.messages[0]
          session.options.onAccessConflict?.(
            error.code,
            localInputId && command.runId === webCommandId && message?.role === 'user'
              ? messageText(message)
              : undefined,
          )
          throw error
        }
        if (
          localInputId &&
          session.options.main &&
          command.runId === this.webCommandId &&
          error instanceof ApiError &&
          command.messages[0]?.role === 'user'
        ) {
          const text = messageText(command.messages[0])
          if (text.trim() && error.status === 409 && error.code === 'MOLDY_CONTEXT_CHANGED')
            session.options.onMainConflict?.(text)
          if (
            text.trim() &&
            !command.forwardedProps?.moldy?.attachmentIds?.length &&
            !command.forwardedProps?.moldy?.composerRefs &&
            !command.forwardedProps?.moldy?.resourceContext &&
            display === session.localInput &&
            outputPolicy === display?.policyVersion()
          ) {
            if (error.status === 422 && error.code === 'CONVERSATION_GATE_POLICY_BLOCKED')
              session.options.onMainBlocked?.(text)
            if (error.status === 429 && error.code === 'quota_exceeded')
              session.options.onMainBlocked?.(text, 'quota')
          }
        }
        const operation = command.forwardedProps?.moldy?.operation
        if (
          (operation === 'edit' || operation === 'regenerate') &&
          error instanceof ApiError &&
          error.status === 409 &&
          (error.code === 'MOLDY_CONTEXT_CHANGED' || error.code === 'HTTP_409')
        )
          session.options.onBranchConflict?.()
        announceLinkRequired(
          error,
          session.options.main,
          session.options.conversationId,
          command.forwardedProps?.moldy?.composerRefs,
        )
      }
      if (error instanceof ApiError && error.status === 429 && error.code === 'quota_exceeded') {
        const parsed = quotaStop.safeParse(error.details)
        if (parsed.success) session.options.onQuotaDenied?.(parsed.data)
      }
      if (localInputId && error instanceof ApiError && conversationGateFailure(error.code))
        display?.replace(localInputId, '')
      const credential = error instanceof ApiError && error.code === 'llm_credential_required'
      const keys = error instanceof ApiError && error.code === KEYS_UNAVAILABLE
      const disconnected =
        error instanceof TypeError ||
        (error instanceof ApiError && error.status >= 500 && !conversationGateFailure(error.code))
      if (
        localInputId &&
        command.runId === this.webCommandId &&
        !signal.aborted &&
        (credential || disconnected) &&
        !(connection && isConnectionRequiredFailure(error)) &&
        session.options.onSendFailure
      ) {
        const message = command.messages[0]
        if (message?.role === 'user') {
          const text = messageText(message)
          let busy = false
          session.options.onSendFailure({
            id: command.runId,
            reason: credential ? 'credential' : keys ? 'keys' : 'connection',
            text,
            retry: async () => {
              if (busy || this.isRunning || session.localInput !== display)
                throw new Error('Conversation changed')
              busy = true
              try {
                const result = await this.submit(input, session.lifetime.signal, false, {
                  revision,
                  webCommandId,
                })
                void result.response.body?.cancel().catch(() => {})
                session.options.onAccepted?.(result.receipt)
              } catch (retryError) {
                busy = false
                throw retryError
              }
            },
          })
          throw new ApiError(
            error instanceof ApiError ? error.status : 503,
            credential ? 'llm_credential_required' : keys ? KEYS_UNAVAILABLE : 'submission_failed',
            'Message was not confirmed',
          )
        }
      }
      throw error
    }
    try {
      const contentType = response.headers.get('Content-Type')?.split(';')[0]?.trim().toLowerCase()
      const json = contentType === QUEUE_RECEIPT_MEDIA_TYPE
      if (contentType !== 'text/event-stream' && !json) {
        throw new Error('Chat command did not return an event stream.')
      }
      const receipt = readAcceptance(response.headers, command.runId)
      const ticket = response.headers.get(privateHeader)
      if (
        !command.resume?.length &&
        ticket &&
        ticket.length <= 4096 &&
        /^[g-v]{32}\.[A-Za-z0-9+/]+=*$/.test(ticket) &&
        !this.documentDetached &&
        isOrgScopeCurrent(session.scope)
      ) {
        session.tickets.unshift({ value: ticket, expires: Date.now() + 900_000 })
        while (
          session.tickets.length > 12 ||
          session.tickets.map((t) => t.value).join(',').length > 6000
        )
          session.tickets.pop()
      }
      const body: unknown = json ? await response.json() : undefined
      const wait = json ? parseConnectionWaitStart(body) : null
      if (json && !wait && activate) {
        throw new Error('Chat command did not return an event stream.')
      }
      if (json) {
        if (
          !receipt.queue ||
          typeof body !== 'object' ||
          !body ||
          !('inputId' in body) ||
          body.inputId !== receipt.queue.inputId
        )
          throw new Error('Chat queue receipt does not match the accepted input.')
      }
      if (wait) {
        announceConnectionWait({ conversationId: session.options.conversationId, ...wait })
        if (connection)
          announceConnectionCommandAccepted({
            conversationId: session.options.conversationId,
            command: connection,
          })
        if (activate) {
          session.options.onConnectionWaitAccepted?.()
          throw connectionRequiredQueueError()
        }
        return { response, receipt }
      }
      if (localInputId) void this.replaceAcceptedInput(localInputId, response.headers)
      if (activate || receipt.physicalRunId !== null) {
        session.selection = receipt.publicRunId
        session.pendingPrimary = activate && !receipt.physicalRunId ? this.reader : undefined
        session.generation++
      }
      if (activate)
        session.options.onAccepted?.({
          ...receipt,
          branched: command.forwardedProps?.moldy?.operation !== undefined,
        })
      if (connection)
        announceConnectionCommandAccepted({
          conversationId: session.options.conversationId,
          command: connection,
        })
      return { response, receipt }
    } catch (error) {
      void response.body?.cancel().catch(() => {})
      throw error
    }
  }

  private decode(reader: Reader, response: () => Promise<Response>) {
    const conversationId = this.session.options.conversationId
    this.reader = reader
    const transport = runHttpRequest(response).pipe(
      catchError((error: unknown) => {
        if (
          reader.terminal &&
          reader.signal.aborted &&
          error instanceof DOMException &&
          error.name === 'AbortError'
        )
          return EMPTY
        throw error
      }),
    )
    return transformHttpEventStream(transport, this.debugLogger).pipe(
      catchError((error: unknown) => {
        if (error instanceof TypeError) reader.signal.throwIfAborted()
        throw error
      }),
      filter(
        (event) =>
          !(
            reader.terminal &&
            event.type === 'RUN_ERROR' &&
            'code' in event &&
            event.code === 'abort' &&
            event.rawEvent instanceof DOMException &&
            event.rawEvent.name === 'AbortError'
          ),
      ),
      map((event) => {
        if (event.type === 'RUN_STARTED' || event.type === 'RUN_FINISHED') {
          if (
            !('threadId' in event) ||
            event.threadId !== conversationId ||
            !('runId' in event) ||
            event.runId !== reader.runId
          ) {
            throw new Error('Chat stream belongs to another run.')
          }
        }
        if (event.type === 'RUN_FINISHED' || event.type === 'RUN_ERROR') {
          reader.terminal = true
          reader.claimRead?.abort()
          if (event.type === 'RUN_ERROR') reader.displayRead?.abort()
        }
        if (event.type !== 'RUN_ERROR' || !('code' in event)) return event
        const gate = conversationGateFailure(event.code)
        if (!gate) return event
        if (
          ('runId' in event && event.runId !== reader.runId) ||
          ('threadId' in event && event.threadId !== conversationId)
        ) {
          throw new Error('Chat stream belongs to another run.')
        }
        const usage = 'usage' in event && gateUsage.safeParse(event.usage)
        const read = 'metadata' in event && interruptedRead.safeParse(event.metadata)
        return {
          type: event.type,
          code: gate.code,
          message: this.session.options.gateNotice?.(gate.notice) ?? gate.code,
          ...(read && read.success && { metadata: read.data }),
          ...(usage && usage.success && { usage: usage.data }),
          ...(typeof event.timestamp === 'number' && { timestamp: event.timestamp }),
        }
      }),
    )
  }

  override run(input: RunAgentInput) {
    const reader: Reader = {
      runId: input.runId,
      source: 'run',
      signal: this.scopeSignal(this.abortController.signal),
    }
    return this.decode(reader, async () => {
      return (await this.submit(input, reader.signal, true)).response
    })
  }

  protected override connect(input: RunAgentInput) {
    const session = this.session
    const signal = this.scopeSignal(this.abortController.signal)
    return defer(async () =>
      session.selection === undefined
        ? (await this.readSnapshot({ signal })).activeRunId
        : session.selection,
    ).pipe(
      switchMap((runId) => {
        const requested: unknown = input.forwardedProps?.runConfig?.moldy?.attachRunId
        if (!runId || (requested !== undefined && requested !== runId)) return EMPTY
        const path = session.path + '/stream?' + new URLSearchParams({ runId })
        return this.decode({ runId, source: 'attach', signal }, () =>
          this.request(path, {
            method: 'GET',
            headers: { Accept: 'text/event-stream' },
            signal,
          }),
        )
      }),
    )
  }

  private observeEvent(event: BaseEvent) {
    const { session, reader } = this
    if (
      !reader ||
      reader.signal.aborted ||
      session.lifetime.signal.aborted ||
      !isOrgScopeCurrent(session.scope)
    )
      return
    if (event.type === 'RUN_FINISHED' || event.type === 'RUN_ERROR') {
      if (session.pendingPrimary === reader) session.pendingPrimary = undefined
      if (session.selection === reader.runId) {
        session.selection = undefined
        session.generation++
      }
    }
    session.options.onPublicEvent?.(event, { source: reader.source, runId: reader.runId })
    if (
      event.type === 'RUN_STARTED' &&
      !reader.terminal &&
      session.pendingPrimary === reader &&
      session.options.onRunClaimed
    ) {
      void this.resolveWorkerClaim(reader)
    }
  }

  private async resolveWorkerClaim(reader: Reader) {
    const session = this.session
    const generation = session.generation
    const claim = new AbortController()
    reader.claimRead = claim
    const signal = anySignal([reader.signal, claim.signal])
    try {
      const snapshot = await this.readSnapshot({ runId: reader.runId, signal })
      if (
        this.reader === reader &&
        !reader.terminal &&
        session.pendingPrimary === reader &&
        (session.selection === reader.runId || session.generation === generation) &&
        snapshot.runId === reader.runId &&
        snapshot.activeRunId === reader.runId &&
        snapshot.physicalRunId
      ) {
        session.pendingPrimary = undefined
        session.selection = reader.runId
        session.generation++
        session.options.onRunClaimed?.({
          publicRunId: reader.runId,
          physicalRunId: snapshot.physicalRunId,
        })
      }
    } catch {}
  }

  private finishReader() {
    if (this.session.pendingPrimary === this.reader) this.session.pendingPrimary = undefined
    this.reader?.claimRead?.abort()
    if (!this.reader?.terminal) this.reader?.displayRead?.abort()
    this.reader = undefined
  }

  override async runAgent(parameters?: RuntimeParameters, subscriber?: AgentSubscriber) {
    if (this.isRunning) throw new Error('This chat agent is already consuming a run.')
    const initialRunId = parameters?.resume?.length
      ? undefined
      : initialChatRunId(this.session.options.conversationId, parameters?.forwardedProps)
    this.webCommandId =
      parameters?.resume?.length || initialRunId
        ? undefined
        : composerCommandId(parameters?.context)
    const runId = initialRunId ?? this.webCommandId ?? digitFreeId(parameters?.runId)
    try {
      return await super.runAgent({ ...parameters, runId }, subscriber)
    } finally {
      this.webCommandId = undefined
      this.finishReader()
    }
  }

  override async connectAgent(parameters?: RuntimeParameters, subscriber?: AgentSubscriber) {
    if (this.isRunning) throw new Error('This chat agent is already consuming a run.')
    this.abortController = parameters?.abortController ?? new AbortController()
    try {
      return await super.connectAgent(parameters, subscriber)
    } finally {
      this.finishReader()
    }
  }

  protected override onError(input: RunAgentInput, error: Error, subscribers: AgentSubscriber[]) {
    if (!(error instanceof Error) || !isConnectionRequiredFailure(error))
      return super.onError(input, error, subscribers)
    let held = false
    const hold: AgentSubscriber = {
      onRunFailed: () => {
        held = true
        return { stopPropagation: true } as AgentStateMutation
      },
    }
    return super.onError(input, error, [...subscribers, hold]).pipe(
      map((mutation) => {
        if (held) throw error
        return mutation
      }),
    )
  }

  private async submitQueueCommand(
    runId: string,
    messages: RunAgentInput['messages'],
    options: MoldyRunOptions,
  ): Promise<QueueRunStartAcceptance> {
    const session = this.session
    const { response, receipt } = await this.submit(
      {
        threadId: session.options.conversationId,
        runId,
        protocolVersion: '1.0',
        messages,
        state: {},
        tools: [],
        context: [],
        forwardedProps: { moldy: options },
      },
      session.lifetime.signal,
      false,
    )
    if (!response.bodyUsed) void response.body?.cancel().catch(() => {})
    if (!receipt.queue) throw new Error('Missing chat queue acceptance.')
    return receipt.queue
  }

  submitQueuedInput(message: QueuedMessage, strategy: 'enqueue' | 'interrupt', requestId: string) {
    return this.submitQueueCommand(
      requestId,
      [{ role: 'user', id: message.id, content: message.text }],
      {
        strategy,
        ...(message.attachmentIds.length ? { attachmentIds: [...message.attachmentIds] } : {}),
        ...(message.composerRefs ? { composerRefs: message.composerRefs } : {}),
        ...(message.resourceContext
          ? { resourceContext: { resources: [...message.resourceContext.resources] } }
          : {}),
      },
    )
  }

  retryFailedInput(inputId: string, requestId: string) {
    return this.submitQueueCommand(requestId, [], { operation: 'retry', retryInputId: inputId })
  }

  dispose() {
    this.session.tickets = []
    this.session.lifetime.abort()
    this.abortRun()
  }
}
