import {
  AssistantRuntimeProvider,
  ComposerPrimitive,
  useAui,
  useAuiState,
  useExternalStoreRuntime,
  type AttachmentAdapter,
  type CompleteAttachment,
  type PendingAttachment,
  type ThreadMessage,
} from '@assistant-ui/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { conversationRunKeys } from '@/lib/hooks/use-conversation-runs'
import { act } from '@testing-library/react'
import { useState, type PropsWithChildren } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor, within } from '../../../../tests/test-utils'
import { conversationRunInputsApi } from '@/lib/api/conversation-run-inputs'
import { createServerMessageQueue } from '@/lib/chat/message-queue/server-message-queue'
import { ServerMessageQueueProvider } from '@/lib/chat/message-queue/server-message-queue-context'
import { queuedInput } from '@/lib/chat/message-queue/__tests__/server-message-queue-test-fixtures'
import { conversationRunsApi } from '@/lib/api/conversation-runs'
import { conversationRunSteersApi, type RunSteerReceipt } from '@/lib/api/conversation-run-steers'
import { ApiError } from '@/lib/api/errors'
import type { ResourceContextReference } from '@/lib/chat/context/resource-context'
import type { ConversationRun } from '@/lib/types'
import { useRunSteerSubmission } from '@/lib/hooks/use-conversation-run-steers'
import { ApplyNowControl, RunSteerHistory } from '../run-steer-controls'

const settings = vi.hoisted(() => ({ mine: vi.fn() }))

vi.mock('@/lib/api/conversation-runs')
vi.mock('@/lib/api/conversation-run-steers')
vi.mock('@/lib/api/feature-settings', () => ({ featureSettingsApi: settings }))

const conversationId = 'conversation-A'
const created = '2026-11-01T00:00:00Z'
const activeRun: ConversationRun = {
  id: 'run-A',
  conversation_id: conversationId,
  agent_id: 'agent-A',
  parent_run_id: null,
  status: 'running',
  source: 'chat',
  worker_instance_id: null,
  interrupt_id: null,
  last_event_id: null,
  input_preview: null,
  error_code: null,
  error_message: null,
  cancel_requested_at: null,
  started_at: created,
  heartbeat_at: null,
  completed_at: null,
  created_at: created,
  updated_at: created,
  metrics: null,
}
const receipt: RunSteerReceipt = {
  id: 'steer-A',
  conversation_id: conversationId,
  run_id: activeRun.id,
  client_request_id: 'request-A',
  sequence: 1,
  text: 'Restrict to local vendors',
  status: 'pending',
  created_at: created,
  applied_at: null,
  queued_input_id: null,
  attachment_ids: [],
  resources: [],
}
const fileRef: ResourceContextReference = {
  kind: 'file',
  id: '11111111-1111-4111-8111-111111111111',
  label: 'brief.pdf',
}

const attachments = {
  accept: '*',
  add: vi.fn<AttachmentAdapter['add']>(),
  send: vi.fn<AttachmentAdapter['send']>(),
  remove: vi.fn<AttachmentAdapter['remove']>(),
} satisfies AttachmentAdapter
function selected(file: File): PendingAttachment {
  return {
    id: `local-${file.name}`,
    type: 'file',
    name: file.name,
    contentType: file.type,
    file,
    status: { type: 'requires-action', reason: 'composer-send' },
  }
}
function uploaded(attachment: PendingAttachment): CompleteAttachment {
  return {
    ...attachment,
    id: `upload-${attachment.name}`,
    status: { type: 'complete' },
    content: [],
  }
}

const onCancel = vi.fn(async () => {})
const onNew = vi.fn(async () => {})
const queue = {
  items: [],
  steerItems: [],
  enqueue: vi.fn(),
  steer: vi.fn(),
  move: vi.fn(),
  edit: vi.fn(),
  remove: vi.fn(),
}

function Runtime({ children, running = true }: PropsWithChildren<{ running?: boolean }>) {
  const runtime = useExternalStoreRuntime<ThreadMessage>({
    messages: [],
    isRunning: running,
    queue,
    onCancel,
    onNew,
    adapters: { attachments },
  })
  return <AssistantRuntimeProvider runtime={runtime}>{children}</AssistantRuntimeProvider>
}

const onInterrupt = vi.fn()

function Send({
  initialReferences = [],
  approvalRunId,
}: {
  initialReferences?: readonly ResourceContextReference[]
  approvalRunId?: string
}) {
  const [references, setReferences] = useState(initialReferences)
  const submission = useRunSteerSubmission(conversationId, references, true, approvalRunId, {
    attachmentAdapter: attachments,
    clearReferences: () => setReferences([]),
  })
  return (
    <>
      <ApplyNowControl
        open
        onOpenChange={() => {}}
        steer={submission}
        onInterrupt={onInterrupt}
        pending={false}
      />
      <ul aria-label="references">
        {references.map((reference) => (
          <li key={reference.id}>{reference.label}</li>
        ))}
      </ul>
    </>
  )
}

function Attachments() {
  const aui = useAui()
  const names = useAuiState((state) =>
    state.composer.attachments.map((attachment) => attachment.name).join(','),
  )
  return (
    <>
      <input
        type="file"
        aria-label="attach"
        onChange={(event) => {
          for (const file of Array.from(event.target.files ?? []))
            void aui.composer.addAttachment(file).catch(() => {})
        }}
      />
      <output aria-label="attached">{names}</output>
    </>
  )
}

function renderSend(initialReferences: readonly ResourceContextReference[] = []) {
  return render(
    <Runtime>
      <ComposerPrimitive.Input />
      <Attachments />
      <Send initialReferences={initialReferences} />
    </Runtime>,
  )
}

function steerSettings(enabled: boolean) {
  return { settings: [], steer_attachments_enabled: enabled }
}
const brief = () => new File(['brief'], 'brief.pdf', { type: 'application/pdf' })

const steer = () => screen.getByRole('button', { name: '진행 중인 작업에 반영' })

beforeEach(() => {
  vi.resetAllMocks()
  settings.mine.mockResolvedValue(steerSettings(false))
  attachments.add.mockImplementation(async ({ file }) => selected(file))
  attachments.send.mockImplementation(async (attachment) => uploaded(attachment))
  attachments.remove.mockResolvedValue(undefined)
  vi.mocked(conversationRunsApi.active).mockResolvedValue(activeRun)
  vi.mocked(conversationRunSteersApi.list).mockResolvedValue([])
  vi.mocked(conversationRunSteersApi.submit).mockImplementation(async (id, request) => ({
    ...receipt,
    conversation_id: id,
    run_id: request.runId,
    client_request_id: request.requestId,
    text: request.text,
    attachment_ids: [...(request.attachmentIds ?? [])],
    resources: [...(request.resourceContext ?? [])],
  }))
})

describe('same-run instructions', () => {
  it('refreshes the previous idle result before the next running draft', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { staleTime: 30000 } } })
    client.setQueryData(conversationRunKeys.active(conversationId), null)
    const user = userEvent.setup()
    render(
      <QueryClientProvider client={client}>
        <Runtime>
          <ComposerPrimitive.Input />
          <Send />
        </Runtime>
      </QueryClientProvider>,
    )
    await user.type(screen.getByRole('textbox'), receipt.text)
    await waitFor(() => expect(steer()).toBeEnabled(), { timeout: 1000 })
    await user.click(steer())
    expect(conversationRunSteersApi.submit).toHaveBeenCalledWith(
      conversationId,
      expect.objectContaining({ runId: activeRun.id }),
    )
    client.clear()
  })

  it('offers a confirmed restart for a run created before steering was enabled', async () => {
    vi.mocked(conversationRunsApi.active).mockResolvedValue({ ...activeRun, steer_enabled: false })
    const user = userEvent.setup()
    renderSend()
    await user.type(screen.getByRole('textbox'), receipt.text)
    await waitFor(() => expect(conversationRunsApi.active).toHaveBeenCalled())
    const restart = screen.getByRole('button', { name: /중단하고 새로 시작/ })
    await waitFor(() => {
      expect(steer()).toBeDisabled()
      expect(restart).toBeEnabled()
    })
    expect(onInterrupt).not.toHaveBeenCalled()
    await user.click(restart)
    expect(onInterrupt).toHaveBeenCalledOnce()
    expect(conversationRunSteersApi.submit).not.toHaveBeenCalled()
  })

  it('sends to the interrupted run while the thread is idle', async () => {
    const user = userEvent.setup()
    render(
      <Runtime running={false}>
        <ComposerPrimitive.Input />
        <Send approvalRunId="interrupted-run" />
      </Runtime>,
    )
    await user.type(screen.getByRole('textbox'), receipt.text)
    expect(screen.getByText('승인 요청을 처리할 때까지 보충 지시를 보류해요.')).toBeVisible()
    expect(screen.queryByRole('button', { name: /중단하고 새로 시작/ })).toBeNull()
    await user.click(screen.getByRole('button', { name: '승인 후 반영' }))
    expect(conversationRunSteersApi.submit).toHaveBeenCalledWith(conversationId, {
      runId: 'interrupted-run',
      text: receipt.text,
      requestId: expect.any(String),
    })
    expect(conversationRunsApi.active).not.toHaveBeenCalled()
    expect(onInterrupt).not.toHaveBeenCalled()
  })

  it.each([false, true])(
    'retries an uncertain response against its original run and request ID (protected lookup failed: %s)',
    async (failedLookup) => {
      const user = userEvent.setup()
      vi.mocked(conversationRunSteersApi.submit).mockImplementationOnce(async () => {
        vi.mocked(conversationRunsApi.active).mockResolvedValue({ ...activeRun, id: 'new-run' })
        if (failedLookup)
          vi.mocked(conversationRunSteersApi.list).mockRejectedValueOnce(
            new ApiError(503, 'CONVERSATION_GATE_STALE_POLICY', 'hidden'),
          )
        throw new TypeError('lost response')
      })
      renderSend()
      const draft = screen.getByRole('textbox')
      await user.type(draft, receipt.text)
      await user.click(steer())
      await user.click(await screen.findByRole('button', { name: '보충 지시 다시 보내기' }))
      await waitFor(() => expect(draft).toHaveValue(''))
      const attempts = vi.mocked(conversationRunSteersApi.submit).mock.calls
      expect(attempts).toHaveLength(2)
      expect(attempts[0]).toEqual([
        conversationId,
        { runId: activeRun.id, requestId: expect.any(String), text: receipt.text },
      ])
      expect(attempts[1]).toEqual(attempts[0])
      expect(queue.enqueue).not.toHaveBeenCalled()
      expect(queue.steer).not.toHaveBeenCalled()
      expect(onNew).not.toHaveBeenCalled()
      expect(onCancel).not.toHaveBeenCalled()
    },
  )

  it('reconciles a lost acknowledgment against the server ledger before offering a retry', async () => {
    const user = userEvent.setup()
    vi.mocked(conversationRunSteersApi.submit).mockImplementationOnce(async (_, request) => {
      vi.mocked(conversationRunSteersApi.list).mockResolvedValue([
        { ...receipt, client_request_id: request.requestId, run_id: request.runId },
      ])
      throw new TypeError('lost acknowledgment')
    })
    renderSend()
    const draft = screen.getByRole('textbox')
    await user.type(draft, receipt.text)
    await user.click(steer())
    await waitFor(() => expect(draft).toHaveValue(''))
    expect(conversationRunSteersApi.submit).toHaveBeenCalledOnce()
    expect(conversationRunSteersApi.list).toHaveBeenCalled()
    expect(screen.queryByRole('button', { name: '보충 지시 다시 보내기' })).toBeNull()
  })

  it('keeps the newer draft when the receipt for the prior draft arrives', async () => {
    const user = userEvent.setup()
    let accept: (row: RunSteerReceipt) => void = () => {
      throw Error('No pending submission')
    }
    vi.mocked(conversationRunSteersApi.submit).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          accept = resolve
        }),
    )
    renderSend()
    const draft = screen.getByRole('textbox')
    await user.type(draft, receipt.text)
    await user.click(steer())
    expect(screen.getByRole('button', { name: '전송 중' })).toBeDisabled()
    await user.clear(draft)
    await user.type(draft, 'another instruction')
    await act(async () => accept(receipt))
    await waitFor(() => expect(steer()).toBeEnabled())
    expect(draft).toHaveValue('another instruction')
  })

  it('preserves a draft containing resource references for another action', async () => {
    const user = userEvent.setup()
    renderSend([fileRef])
    const draft = screen.getByRole('textbox')
    await user.type(draft, 'Explain this reference')
    expect(steer()).toBeDisabled()
    await user.click(steer())
    expect(conversationRunSteersApi.submit).not.toHaveBeenCalled()
    expect(draft).toHaveValue('Explain this reference')
  })

  it('disables submission while the server reports an outstanding interrupt', async () => {
    const user = userEvent.setup()
    vi.mocked(conversationRunsApi.active).mockResolvedValue({
      ...activeRun,
      status: 'interrupted',
      interrupt_id: 'interrupt-A',
    })
    renderSend()
    await user.type(screen.getByRole('textbox'), 'do next')
    expect(steer()).toBeDisabled()
    expect(conversationRunSteersApi.submit).not.toHaveBeenCalled()
  })

  it('sends to a running resume even when it retains the resolved interrupt ID', async () => {
    const user = userEvent.setup()
    vi.mocked(conversationRunsApi.active).mockResolvedValue({
      ...activeRun,
      id: 'resumed-run',
      parent_run_id: activeRun.id,
      source: 'resume',
      interrupt_id: 'interrupt-A',
    })
    renderSend()
    const draft = screen.getByRole('textbox')
    await user.type(draft, receipt.text)
    await waitFor(() => expect(steer()).toBeEnabled())
    await user.click(steer())
    expect(conversationRunSteersApi.submit).toHaveBeenCalledWith(conversationId, {
      runId: 'resumed-run',
      requestId: expect.any(String),
      text: receipt.text,
    })
    await waitFor(() => expect(draft).toHaveValue(''))
  })

  it('keeps checking a pending instruction after the run has finished', async () => {
    const rolled = queuedInput({ id: 'queue-A', conversation_id: conversationId })
    const controller = createServerMessageQueue({
      conversationId,
      api: {
        ...conversationRunInputsApi,
        list: vi.fn(async () => ({ items: [rolled], queue_paused: false })),
      },
      submit: vi.fn(),
      createRequestId: vi.fn(),
      onClaimedRun: vi.fn(),
    })
    const refresh = vi.spyOn(controller, 'refresh')
    vi.mocked(conversationRunSteersApi.list)
      .mockResolvedValueOnce([receipt])
      .mockResolvedValue([{ ...receipt, status: 'queued', queued_input_id: rolled.id }])
    render(
      <Runtime running={false}>
        <ServerMessageQueueProvider controller={controller}>
          <RunSteerHistory conversationId={conversationId} />
        </ServerMessageQueueProvider>
      </Runtime>,
    )
    expect(await screen.findByText('접수됨')).toBeVisible()
    expect(refresh).not.toHaveBeenCalled()
    expect(controller.getSnapshot().items).toHaveLength(0)
    expect(await screen.findByText('다음 요청으로 이월', {}, { timeout: 5000 })).toBeVisible()
    await waitFor(() => expect(refresh).toHaveBeenCalledOnce())
    expect(controller.getSnapshot().items).toEqual([rolled])
    expect(screen.queryByText('접수됨')).toBeNull()
    expect(screen.getAllByRole('listitem')).toHaveLength(1)
  })

  it('lists only what the user typed, not what an agent sent to the run', async () => {
    vi.mocked(conversationRunSteersApi.list).mockResolvedValue([
      { ...receipt, source: 'user_steer' },
      { ...receipt, id: 'steer-B', sequence: 2, text: 'No source yet' },
      {
        ...receipt,
        id: 'steer-C',
        sequence: 3,
        text: 'From a subagent',
        source: 'subagent_result',
      },
    ])
    render(
      <Runtime running={false}>
        <RunSteerHistory conversationId={conversationId} />
      </Runtime>,
    )
    expect(await screen.findByText(receipt.text)).toBeVisible()
    expect(screen.getByText('No source yet')).toBeVisible()
    expect(screen.queryByText('From a subagent')).toBeNull()
    expect(screen.getAllByRole('listitem')).toHaveLength(2)
  })

  it('opens older receipts on demand and returns to the latest page', async () => {
    const user = userEvent.setup()
    const makeReceipt = (sequence: number): RunSteerReceipt => ({
      ...receipt,
      id: `steer-${sequence}`,
      client_request_id: `request-${sequence}`,
      sequence,
      text: `Instruction ${sequence}`,
      status: 'applied',
      applied_at: '2026-11-01T00:05:00Z',
    })
    const recent = Array.from({ length: 50 }, (_, index) => makeReceipt(index + 101))
    const unresolved: RunSteerReceipt = {
      ...makeReceipt(100),
      status: 'needs_review',
      applied_at: null,
    }
    vi.mocked(conversationRunSteersApi.list).mockResolvedValue(recent)
    vi.mocked(conversationRunSteersApi.listBefore).mockResolvedValue([unresolved, unresolved])
    render(
      <Runtime running={false}>
        <RunSteerHistory conversationId={conversationId} />
      </Runtime>,
    )
    expect(await screen.findByText('Instruction 150')).toBeVisible()
    expect(screen.getAllByRole('listitem')).toHaveLength(50)
    expect(conversationRunSteersApi.listBefore).not.toHaveBeenCalled()

    await user.click(screen.getByRole('button', { name: '이전 지시 보기' }))
    const older = await screen.findByText('Instruction 100')
    expect(conversationRunSteersApi.listBefore).toHaveBeenCalledWith(
      conversationId,
      101,
      expect.any(AbortSignal),
    )
    expect(older.closest('li')).toHaveTextContent('반영 여부 확인 필요')
    expect(screen.getAllByText('Instruction 100')).toHaveLength(1)

    await user.click(screen.getByRole('button', { name: '최근 지시 보기' }))
    expect(await screen.findByText('Instruction 150')).toBeVisible()
    expect(screen.queryByText('Instruction 100')).toBeNull()
    expect(screen.getAllByRole('listitem')).toHaveLength(50)
  })

  it('restores persisted statuses for completed runs and opens criteria review only on request', async () => {
    const user = userEvent.setup()
    const review = vi.fn<(event: Event) => void>()
    window.addEventListener('moldy:review-steer-criterion', review)
    const history = (goalId: string) => (
      <Runtime running={false}>
        <section id="conversation-goal" data-steer-conversation={goalId} />
        <RunSteerHistory conversationId={conversationId} />
      </Runtime>
    )
    try {
      vi.mocked(conversationRunSteersApi.list).mockResolvedValue([receipt])
      const first = render(history('other-conversation'))
      expect(await screen.findByText('접수됨')).toBeVisible()
      expect(screen.queryByRole('button', { name: '완료 조건에도 반영' })).toBeNull()
      first.unmount()

      vi.mocked(conversationRunSteersApi.list).mockResolvedValue([
        { ...receipt, status: 'applied', applied_at: '2026-11-01T00:05:00Z' },
        {
          ...receipt,
          id: 'steer-B',
          text: 'Add a chart',
          status: 'queued',
          queued_input_id: 'queue-B',
        },
        { ...receipt, id: 'steer-C', text: 'Check the result', status: 'needs_review' },
      ])
      render(history(conversationId))
      const applied = await screen.findByText('반영됨')
      const appliedItem = applied.closest('li')
      if (!appliedItem) throw Error('Expected receipt row')
      expect(appliedItem).toHaveTextContent(receipt.text)
      expect(screen.getByText('다음 요청으로 이월').closest('li')).toHaveTextContent('Add a chart')
      expect(screen.getByText('반영 여부 확인 필요').closest('li')).toHaveTextContent(
        'Check the result',
      )
      expect(review).not.toHaveBeenCalled()
      await user.click(within(appliedItem).getByRole('button', { name: '완료 조건에도 반영' }))
      expect(review).toHaveBeenCalledOnce()
      expect(review.mock.calls[0][0]).toMatchObject({
        detail: { conversationId, text: receipt.text },
      })
      expect(conversationRunSteersApi.submit).not.toHaveBeenCalled()
    } finally {
      window.removeEventListener('moldy:review-steer-criterion', review)
    }
  })
})

describe('instructions with attachments and references', () => {
  const attach = async (user: ReturnType<typeof userEvent.setup>, file = brief()) => {
    await user.upload(screen.getByLabelText('attach'), file)
    await waitFor(() => expect(screen.getByLabelText('attached')).toHaveTextContent(file.name))
  }

  it('keeps them for another action where the installation applies text only', async () => {
    const user = userEvent.setup()
    renderSend([fileRef])
    await attach(user)
    await user.type(screen.getByRole('textbox'), 'Use the attached brief')
    await waitFor(() => expect(conversationRunsApi.active).toHaveBeenCalled())
    await waitFor(() => expect(settings.mine).toHaveBeenCalled())

    expect(steer()).toBeDisabled()
    expect(screen.getByText(/첨부와 참조를 제외한 텍스트만/)).toBeVisible()
    await user.click(steer())
    expect(attachments.send).not.toHaveBeenCalled()
    expect(conversationRunSteersApi.submit).not.toHaveBeenCalled()
    expect(screen.getByLabelText('attached')).toHaveTextContent('brief.pdf')
  })

  it('sends the uploaded attachment and the references, then clears them', async () => {
    settings.mine.mockResolvedValue(steerSettings(true))
    const user = userEvent.setup()
    renderSend([fileRef])
    await attach(user)
    const draft = screen.getByRole('textbox')
    await user.type(draft, 'Use the attached brief')
    await waitFor(() => expect(steer()).toBeEnabled())
    await user.click(steer())

    await waitFor(() => expect(conversationRunSteersApi.submit).toHaveBeenCalledOnce())
    expect(vi.mocked(conversationRunSteersApi.submit).mock.calls[0]).toEqual([
      conversationId,
      {
        runId: activeRun.id,
        text: 'Use the attached brief',
        requestId: expect.any(String),
        attachmentIds: ['upload-brief.pdf'],
        resourceContext: [fileRef],
      },
    ])
    await waitFor(() => expect(draft).toHaveValue(''))
    expect(screen.getByLabelText('attached')).toHaveTextContent('')
    expect(
      within(screen.getByRole('list', { name: 'references' })).queryAllByRole('listitem'),
    ).toHaveLength(0)
  })

  it('sends text alone exactly as before when the switch is on', async () => {
    settings.mine.mockResolvedValue(steerSettings(true))
    const user = userEvent.setup()
    renderSend()
    await user.type(screen.getByRole('textbox'), receipt.text)
    await waitFor(() => expect(steer()).toBeEnabled())
    await user.click(steer())
    await waitFor(() => expect(conversationRunSteersApi.submit).toHaveBeenCalledOnce())
    const [, request] = vi.mocked(conversationRunSteersApi.submit).mock.calls[0]
    expect(Object.keys(request).sort()).toEqual(['requestId', 'runId', 'text'])
    expect(attachments.send).not.toHaveBeenCalled()
  })

  it('waits while a file is still uploading', async () => {
    settings.mine.mockResolvedValue(steerSettings(true))
    attachments.add.mockImplementation(async function* ({ file }) {
      yield { ...selected(file), status: { type: 'running', reason: 'uploading', progress: 0.5 } }
      await new Promise<never>(() => {})
    })
    const user = userEvent.setup()
    renderSend()
    await attach(user)
    await user.type(screen.getByRole('textbox'), 'Use the attached brief')
    await waitFor(() => expect(conversationRunsApi.active).toHaveBeenCalled())
    await waitFor(() => expect(settings.mine).toHaveBeenCalled())

    expect(steer()).toBeDisabled()
    expect(
      screen.getByText('첨부 파일이 준비되면 진행 중인 작업에 반영할 수 있어요.'),
    ).toBeVisible()
    await user.click(steer())
    expect(conversationRunSteersApi.submit).not.toHaveBeenCalled()
  })

  it('retries an uncertain response with the same attachments, references and request ID', async () => {
    settings.mine.mockResolvedValue(steerSettings(true))
    vi.mocked(conversationRunSteersApi.submit).mockRejectedValueOnce(new TypeError('lost response'))
    const user = userEvent.setup()
    renderSend([fileRef])
    await attach(user)
    const draft = screen.getByRole('textbox')
    await user.type(draft, 'Use the attached brief')
    await waitFor(() => expect(steer()).toBeEnabled())
    await user.click(steer())
    await user.click(await screen.findByRole('button', { name: '보충 지시 다시 보내기' }))
    await waitFor(() => expect(draft).toHaveValue(''))

    const attempts = vi.mocked(conversationRunSteersApi.submit).mock.calls
    expect(attempts).toHaveLength(2)
    expect(attempts[0][1]).toMatchObject({
      attachmentIds: ['upload-brief.pdf'],
      resourceContext: [fileRef],
    })
    expect(attempts[1]).toEqual(attempts[0])
    expect(attachments.send).toHaveBeenCalledOnce()
  })

  it('keeps the draft and says why when the installation turned attachments off', async () => {
    settings.mine.mockResolvedValue(steerSettings(true))
    vi.mocked(conversationRunSteersApi.submit).mockRejectedValueOnce(
      new ApiError(409, 'STEER_ATTACHMENTS_DISABLED', 'Attachments go with the next run only'),
    )
    const user = userEvent.setup()
    renderSend([fileRef])
    await attach(user)
    const draft = screen.getByRole('textbox')
    await user.type(draft, 'Use the attached brief')
    await waitFor(() => expect(steer()).toBeEnabled())
    await user.click(steer())

    expect(await screen.findByText(/첨부와 참조를 진행 중인 작업에 반영할 수 없어요/)).toBeVisible()
    expect(draft).toHaveValue('Use the attached brief')
    expect(screen.getByLabelText('attached')).toHaveTextContent('brief.pdf')
    expect(screen.getByRole('list', { name: 'references' })).toHaveTextContent('brief.pdf')
    expect(screen.queryByRole('button', { name: '보충 지시 다시 보내기' })).toBeNull()
  })

  it('shows how many attachments and references a past instruction carried', async () => {
    vi.mocked(conversationRunSteersApi.list).mockResolvedValue([
      { ...receipt, attachment_ids: ['upload-A', 'upload-B'], resources: [fileRef] },
    ])
    render(
      <Runtime running={false}>
        <RunSteerHistory conversationId={conversationId} />
      </Runtime>,
    )
    expect(await screen.findByText('첨부 2개 · 참조 1개')).toBeVisible()
  })
})
