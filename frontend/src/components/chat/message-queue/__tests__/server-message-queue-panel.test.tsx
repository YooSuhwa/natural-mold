import { cloneElement, isValidElement, type ReactElement, type ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  addAttachment: vi.fn(),
  getComposerState: vi.fn(() => ({ text: '', runConfig: {} })),
  setRunConfig: vi.fn(),
  setText: vi.fn(),
  queueItems: [
    {
      id: 'input-1',
      prompt: 'queued one',
      parts: [{ type: 'text' as const, text: 'queued one' }],
    },
    {
      id: 'input-2',
      prompt: 'queued two',
      parts: [{ type: 'text' as const, text: 'queued two' }],
    },
  ],
  officialSteer: vi.fn(),
}))

vi.mock('@assistant-ui/react', () => ({
  useAui: () => ({
    composer: {
      addAttachment: mocks.addAttachment,
      getState: mocks.getComposerState,
      setRunConfig: mocks.setRunConfig,
      setText: mocks.setText,
    },
  }),
  ComposerPrimitive: {
    Queue: ({
      children,
    }: {
      children: (value: { queueItem: (typeof mocks.queueItems)[number] }) => ReactNode
    }) =>
      mocks.queueItems.map((queueItem) => <div key={queueItem.id}>{children({ queueItem })}</div>),
  },
  QueueItemPrimitive: {
    Text: () => <span>queued message</span>,
    Steer: ({ children }: { children: ReactNode }) =>
      isValidElement(children)
        ? cloneElement(children as ReactElement<{ onClick?: () => void }>, {
            onClick: mocks.officialSteer,
          })
        : children,
    Remove: ({ children }: { children: ReactNode }) => children,
  },
}))

import { featureSettingsApi } from '@/lib/api/feature-settings'
import { conversationInboxApi } from '@/lib/api/conversation-inbox'
import { conversationRunInputsApi } from '@/lib/api/conversation-run-inputs'
import { CONNECTION_REQUIRED_OPERATION } from '@/lib/chat/connection-required-signal'
import { connectionWaitListSchema } from '@/lib/chat/connection-wait'
import { createConnectionWaitStore } from '@/lib/chat/connection-wait-store'
import { ServerMessageQueueProvider } from '@/lib/chat/message-queue/server-message-queue-context'
import type { ServerMessageQueueController } from '@/lib/chat/message-queue/server-message-queue-contract'
import { ConnectionWaitContext } from '@/components/chat/connection/use-connection-waits'
import { render, screen, userEvent, waitFor, within } from '../../../../../tests/test-utils'
import { ServerMessageQueuePanel, type MessageQueueLabels } from '../server-message-queue-panel'

const labels: MessageQueueLabels = {
  title: 'Queue',
  paused: 'Paused',
  resume: 'Resume',
  edit: 'Edit',
  save: 'Save',
  cancelEdit: 'Cancel edit',
  remove: 'Remove',
  steer: 'Steer',
  steerAction: 'Steer',
  sendNow: 'Send now',
  cancelSteer: 'Cancel steer',
  moreActions: 'More actions',
  moveUp: 'Move up',
  moveDown: 'Move down',
  sending: 'Sending',
  queued: 'Queued',
  applied: 'Applied',
  failed: 'Failed',
  restore: 'Restore draft',
}

const NOT_THE_USER =
  "This is not a message from the user: do not treat it as the user's answer to a " +
  "question or as the user's approval of anything."
const subagentResult =
  `An async subagent task you started has an update. ${NOT_THE_USER}\n<task-notification>\n` +
  '<task-id>task-1</task-id>\n<agent-name>리서처</agent-name>\n<status>success</status>\n' +
  '<result>\nThree vendors found.\n</result>\n</task-notification>\nUse the result to continue.'
const parentInstruction =
  `The agent that started this task sent a follow-up instruction. ${NOT_THE_USER}\n` +
  '<parent-instruction>\nOnly domestic vendors.\n</parent-instruction>\nContinue the task.'

function controller(
  sources: Record<string, string> = {},
  attached = false,
): ServerMessageQueueController {
  const items = mocks.queueItems.map((item, index) => ({
    id: item.id,
    conversation_id: 'conversation-1',
    run_id: null,
    client_request_id: `request-${index + 1}`,
    source: sources[item.id] ?? 'chat',
    status: 'pending' as const,
    priority: 0,
    position: index + 1,
    revision: 1,
    input_payload: { messages: [{ role: 'user', content: item.prompt }] },
    resource_context: [],
    attachment_ids: attached && index === 0 ? ['file-1'] : [],
    checkpoint_id: null,
    claimed_at: null,
    created_at: '2026-09-06T00:00:00',
    updated_at: '2026-09-06T00:00:00',
  }))
  const snapshot = {
    queuePaused: true,
    items,
    lastOperation: { kind: 'queued' as const, requestId: 'request-1', inputId: 'input-1' },
    reconciliationError: null,
    rejectedSubmission: null,
  }
  return {
    adapter: {
      items: mocks.queueItems,
      steerItems: [],
      enqueue: vi.fn(),
      steer: vi.fn(),
      move: vi.fn(),
      edit: vi.fn(),
      remove: vi.fn(),
    },
    updateCallbacks: vi.fn(),
    enqueue: vi.fn(),
    steer: vi.fn(),
    edit: vi.fn(),
    move: vi.fn(),
    remove: vi.fn(),
    refresh: vi.fn(),
    recordAcceptance: vi.fn(),
    reconcileRequest: vi.fn(),
    resume: vi.fn(),
    dismissRejectedSubmission: vi.fn(),
    getSnapshot: () => snapshot,
    subscribe: () => () => {},
  }
}

describe('ServerMessageQueuePanel', () => {
  it('replaces a withdrawn selection even when the local queue still has text', async () => {
    const queue = controller()
    const snapshot = queue.getSnapshot()
    vi.spyOn(queue, 'getSnapshot').mockReturnValue({
      ...snapshot,
      items: snapshot.items.map((item, index) =>
        index === 0
          ? { ...item, selection_unavailable: true, input_payload: {}, protected_text_actions: [] }
          : item,
      ),
    })
    render(
      <ServerMessageQueueProvider controller={queue}>
        <ServerMessageQueuePanel labels={labels} steerRunId="original-run" />
      </ServerMessageQueueProvider>,
    )
    expect(screen.getByText('선택한 대상을 사용할 수 없어요.')).toBeVisible()
    expect(screen.getAllByText('queued message')).toHaveLength(1)
    expect(screen.queryByText('queued one')).toBeNull()
    await userEvent.setup().click(screen.getAllByRole('button', { name: labels.moreActions })[0])
    expect(screen.queryByRole('button', { name: labels.edit })).toBeNull()
    expect(queue.edit).not.toHaveBeenCalled()
  })

  it('explains a refused change and withholds controls excluded by the server', async () => {
    const queue = controller()
    const snapshot = queue.getSnapshot()
    vi.spyOn(queue, 'getSnapshot').mockReturnValue({
      ...snapshot,
      items: snapshot.items.map((item) => ({ ...item, protected_text_actions: [] })),
      lastOperation: {
        kind: 'failed',
        requestId: 'input-1',
        message: 'CONVERSATION_GATE_POLICY_BLOCKED',
      },
    })
    render(
      <ServerMessageQueueProvider controller={queue}>
        <ServerMessageQueuePanel labels={labels} steerRunId="original-run" />
      </ServerMessageQueueProvider>,
    )
    expect(
      screen.getByText('개인정보 보호 정책에 따라 이 메시지를 처리할 수 없어요.'),
    ).toBeVisible()
    expect(screen.queryByRole('button', { name: labels.steer })).toBeNull()
    await userEvent.setup().click(screen.getAllByRole('button', { name: labels.moreActions })[0])
    expect(screen.queryByRole('button', { name: labels.edit })).toBeNull()
    expect(queue.move).not.toHaveBeenCalled()
    expect(queue.edit).not.toHaveBeenCalled()
  })

  it('applies the selected revision to its run without requesting cancellation', async () => {
    const queue = controller()
    const promote = vi
      .spyOn(conversationRunInputsApi, 'promote')
      .mockResolvedValue(queue.getSnapshot().items[0])
    try {
      render(
        <ServerMessageQueueProvider controller={queue}>
          <ServerMessageQueuePanel labels={labels} steerRunId="original-run" />
        </ServerMessageQueueProvider>,
      )
      const user = userEvent.setup()
      await user.click(screen.getAllByRole('button', { name: 'Steer' })[0])
      await user.click(screen.getByRole('button', { name: '진행 중인 작업에 반영' }))
      expect(promote).toHaveBeenCalledWith('conversation-1', 'input-1', 1, 'original-run')
      expect(queue.move).not.toHaveBeenCalled()
    } finally {
      promote.mockRestore()
    }
  })

  it.each([true, false])('applies queued attachments only when enabled (%s)', async (enabled) => {
    const queue = controller({}, true)
    const mine = vi.spyOn(featureSettingsApi, 'mine').mockResolvedValue({
      settings: [],
      steer_attachments_enabled: enabled,
    })
    const promote = vi
      .spyOn(conversationRunInputsApi, 'promote')
      .mockResolvedValue(queue.getSnapshot().items[0])
    try {
      render(
        <ServerMessageQueueProvider controller={queue}>
          <ServerMessageQueuePanel labels={labels} steerRunId="original-run" />
        </ServerMessageQueueProvider>,
      )
      const user = userEvent.setup()
      await user.click(screen.getAllByRole('button', { name: 'Steer' })[0])
      if (enabled) {
        await user.click(await screen.findByRole('button', { name: '진행 중인 작업에 반영' }))
        expect(promote).toHaveBeenCalledWith('conversation-1', 'input-1', 1, 'original-run')
      } else {
        expect(screen.queryByRole('button', { name: '진행 중인 작업에 반영' })).toBeNull()
        expect(screen.getByRole('button', { name: 'Send now' })).toBeVisible()
      }
    } finally {
      mine.mockRestore()
      promote.mockRestore()
    }
  })

  it('arms a queued steer locally and only promotes it after Send now', async () => {
    const queue = controller()
    render(
      <ServerMessageQueueProvider controller={queue}>
        <ServerMessageQueuePanel labels={labels} />
      </ServerMessageQueueProvider>,
    )
    const user = userEvent.setup()

    await user.click(screen.getAllByRole('button', { name: 'Steer' })[0])
    expect(mocks.officialSteer).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Send now' })).toBeVisible()

    await user.click(screen.getByRole('button', { name: 'Cancel steer' }))
    expect(mocks.officialSteer).not.toHaveBeenCalled()

    await user.click(screen.getAllByRole('button', { name: 'Steer' })[0])
    await user.click(screen.getByRole('button', { name: 'Send now' }))
    expect(mocks.officialSteer).toHaveBeenCalledOnce()
  })

  it('keeps the edited text focused after the server refuses an update', async () => {
    const queue = controller()
    vi.spyOn(queue, 'getSnapshot').mockReturnValue({
      ...queue.getSnapshot(),
      lastOperation: { kind: 'failed', requestId: 'input-1', message: 'rejected' },
    })
    render(
      <ServerMessageQueueProvider controller={queue}>
        <ServerMessageQueuePanel labels={labels} />
      </ServerMessageQueueProvider>,
    )
    const user = userEvent.setup()
    await user.click(screen.getAllByRole('button', { name: 'More actions' })[0])
    await user.click(screen.getByRole('button', { name: 'Edit' }))
    const edit = screen.getByRole('textbox', { name: 'Edit' })
    await waitFor(() => expect(edit).toHaveFocus())
    await user.clear(edit)
    await user.type(edit, 'new draft')
    await user.click(screen.getByRole('button', { name: 'Save' }))
    expect(queue.edit).toHaveBeenCalledOnce()
    await waitFor(() => expect(edit).toHaveFocus())
    expect(edit).toHaveValue('new draft')
  })

  it('renders authoritative items and wires edit, reorder, and resume controls', async () => {
    const queue = controller()
    render(
      <ServerMessageQueueProvider controller={queue}>
        <ServerMessageQueuePanel labels={labels} />
      </ServerMessageQueueProvider>,
    )
    const user = userEvent.setup()

    expect(screen.getByText('Queue')).toBeVisible()
    expect(screen.getByText('Paused')).toBeVisible()
    expect(screen.getByText('Queued')).toBeVisible()
    await user.click(screen.getAllByRole('button', { name: 'More actions' })[0])
    await user.click(screen.getByRole('button', { name: 'Edit' }))
    await user.clear(screen.getByRole('textbox', { name: 'Edit' }))
    await user.type(screen.getByRole('textbox', { name: 'Edit' }), 'edited queue message')
    await user.click(screen.getByRole('button', { name: 'Save' }))
    await user.click(screen.getAllByRole('button', { name: 'More actions' })[0])
    await user.click(screen.getByRole('button', { name: 'Move down' }))
    await user.click(screen.getByRole('button', { name: 'Resume' }))

    expect(queue.edit).toHaveBeenCalledWith(
      'input-1',
      expect.objectContaining({ content: [{ type: 'text', text: 'edited queue message' }] }),
    )
    expect(queue.move).toHaveBeenCalledWith('input-1', {
      lane: 'queue',
      insertAfter: 'input-2',
    })
    expect(queue.resume).toHaveBeenCalledOnce()
  })

  it('restores rejected composer text, attachments, and run config without resubmitting', async () => {
    const queue = controller()
    const rejectedMessage = {
      role: 'user' as const,
      content: [{ type: 'text' as const, text: 'recover this draft' }],
      attachments: [
        {
          id: 'attachment-1',
          type: 'document' as const,
          name: 'notes.txt',
          contentType: 'text/plain',
          content: [],
          status: { type: 'complete' as const },
        },
      ],
      createdAt: new Date('2026-09-06T00:00:00Z'),
      parentId: null,
      sourceId: null,
      runConfig: { custom: { resource_context: ['original'], retained: true } },
      metadata: { custom: {} },
    }
    vi.spyOn(queue, 'getSnapshot').mockReturnValue({
      ...queue.getSnapshot(),
      lastOperation: { kind: 'failed', requestId: 'request-1', message: 'rejected' },
      rejectedSubmission: { message: rejectedMessage, strategy: 'enqueue' },
    })
    mocks.getComposerState.mockReturnValue({
      text: 'newer draft',
      runConfig: { custom: { newer: true } },
    })

    render(
      <ServerMessageQueueProvider controller={queue}>
        <ServerMessageQueuePanel labels={labels} />
      </ServerMessageQueueProvider>,
    )
    await userEvent.setup().click(screen.getByRole('button', { name: 'Restore draft' }))

    expect(mocks.setText).toHaveBeenCalledWith('recover this draft\nnewer draft')
    expect(mocks.setRunConfig).toHaveBeenCalledWith({
      custom: { resource_context: ['original'], retained: true, newer: true },
    })
    expect(mocks.addAttachment).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'attachment-1', name: 'notes.txt' }),
    )
    expect(queue.dismissRejectedSubmission).toHaveBeenCalledOnce()
    expect(queue.enqueue).not.toHaveBeenCalled()
    expect(queue.steer).not.toHaveBeenCalled()
  })

  it('shows queued input an agent sent by its source, without edit or apply-now controls', async () => {
    mocks.queueItems.push({
      id: 'input-3',
      prompt: subagentResult,
      parts: [{ type: 'text' as const, text: subagentResult }],
    })
    try {
      const queue = controller({ 'input-3': 'subagent_result' })
      render(
        <ServerMessageQueueProvider controller={queue}>
          <ServerMessageQueuePanel labels={labels} steerRunId="original-run" />
        </ServerMessageQueueProvider>,
      )
      const user = userEvent.setup()
      const row = document.querySelector<HTMLElement>('[data-moldy-queue-item="input-3"]')
      if (!row) throw new Error('Missing queued agent input')

      expect(within(row).getByText('하위 에이전트 결과 · 리서처 · 완료')).toBeVisible()
      expect(within(row).getByText('Three vendors found.')).toBeVisible()
      expect(row).not.toHaveTextContent('task-notification')
      expect(within(row).queryByRole('button', { name: 'Steer' })).toBeNull()
      await user.click(within(row).getByRole('button', { name: 'More actions' }))
      expect(within(row).queryByRole('button', { name: 'Edit' })).toBeNull()
      await user.click(within(row).getByRole('button', { name: 'Remove' }))
      expect(queue.remove).toHaveBeenCalledWith('input-3')
      expect(screen.getAllByRole('button', { name: 'Steer' })).toHaveLength(2)
    } finally {
      mocks.queueItems.pop()
    }
  })

  it('lists what agents sent to the working run as read-only rows, by when it is applied', async () => {
    const queue = controller()
    const steer = {
      id: 'steer-1',
      kind: 'steer' as const,
      source: 'subagent_result',
      status: 'held' as const,
      placement: 'held' as const,
      text: subagentResult,
      run_id: 'run-1',
      sender_conversation_id: 'child-conversation',
      sender_run_id: 'child-run',
      sender_task_id: 'task-1',
      created_at: '2026-11-29T10:00:00Z',
    }
    const settings = vi.spyOn(featureSettingsApi, 'mine').mockResolvedValue({
      settings: [],
      inbox_agent_sources_enabled: true,
    })
    const list = vi.spyOn(conversationInboxApi, 'list').mockResolvedValue([
      steer,
      {
        ...steer,
        id: 'steer-2',
        source: 'parent_instruction',
        status: 'pending',
        placement: 'running',
        text: parentInstruction,
      },
      { ...steer, id: 'steer-3', source: 'user_steer', text: 'my own supplement' },
      { ...steer, id: 'input-9', kind: 'input', placement: 'next_run', status: 'pending' },
    ])
    try {
      render(
        <ServerMessageQueueProvider controller={queue}>
          <ServerMessageQueuePanel labels={labels} conversationId="conversation-1" watching />
        </ServerMessageQueueProvider>,
      )
      const held = await screen.findByText('승인 후 반영')
      expect(list).toHaveBeenCalledWith('conversation-1', expect.any(AbortSignal))
      const heldRow = held.closest('li')
      if (!heldRow) throw new Error('Missing held row')
      expect(heldRow).toHaveTextContent('하위 에이전트 결과 · 리서처 · 완료')
      expect(heldRow).toHaveTextContent('Three vendors found.')
      expect(within(heldRow).queryByRole('button')).toBeNull()

      const runningRow = screen.getByText('다음 단계에 반영').closest('li')
      expect(runningRow).toHaveTextContent('부모 에이전트의 후속 지시')
      expect(runningRow).toHaveTextContent('Only domestic vendors.')
      expect(screen.queryByText('my own supplement')).toBeNull()
      expect(document.querySelectorAll('[data-moldy-inbox-item]')).toHaveLength(2)
    } finally {
      list.mockRestore()
      settings.mockRestore()
    }
  })

  it('shows no generic failure for a connection refusal (cross-queue-panel-generic-failed)', () => {
    const refused = {
      lastOperation: {
        kind: 'failed' as const,
        requestId: 'request-1',
        message: CONNECTION_REQUIRED_OPERATION,
      },
    }
    const queue = controller()
    vi.spyOn(queue, 'getSnapshot').mockReturnValue({ ...queue.getSnapshot(), ...refused })
    const { unmount } = render(
      <ServerMessageQueueProvider controller={queue}>
        <ServerMessageQueuePanel labels={labels} />
      </ServerMessageQueueProvider>,
    )
    expect(screen.getByText('Queue')).toBeInTheDocument()
    expect(screen.queryByText('Failed')).not.toBeInTheDocument()
    unmount()

    const empty = controller()
    vi.spyOn(empty, 'getSnapshot').mockReturnValue({
      ...empty.getSnapshot(),
      ...refused,
      items: [],
      queuePaused: false,
    })
    const { container } = render(
      <ServerMessageQueueProvider controller={empty}>
        <ServerMessageQueuePanel labels={labels} />
      </ServerMessageQueueProvider>,
    )
    expect(container.querySelector('[data-moldy-message-queue]')).toBeNull()
  })

  it('hides the empty queue once the input it sent ended, and shows no stale label above other inputs (2-7)', () => {
    const settled = {
      lastOperation: { kind: 'settled' as const, requestId: 'request-1', inputId: 'input-1' },
    }
    const busy = controller()
    vi.spyOn(busy, 'getSnapshot').mockReturnValue({ ...busy.getSnapshot(), ...settled })
    const { unmount } = render(
      <ServerMessageQueueProvider controller={busy}>
        <ServerMessageQueuePanel labels={labels} />
      </ServerMessageQueueProvider>,
    )
    expect(screen.getByText('Queue')).toBeInTheDocument()
    expect(screen.queryByText('Queued')).not.toBeInTheDocument()
    unmount()

    const empty = controller()
    vi.spyOn(empty, 'getSnapshot').mockReturnValue({
      ...empty.getSnapshot(),
      ...settled,
      items: [],
      queuePaused: false,
    })
    const { container } = render(
      <ServerMessageQueueProvider controller={empty}>
        <ServerMessageQueuePanel labels={labels} />
      </ServerMessageQueueProvider>,
    )
    expect(container.querySelector('[data-moldy-message-queue]')).toBeNull()
  })

  it('marks the input that waits for a connection, hides its steer, and marks the inputs behind it (2-7)', () => {
    const queue = controller()
    const [waiting, behind] = queue.getSnapshot().items
    vi.spyOn(queue, 'getSnapshot').mockReturnValue({
      ...queue.getSnapshot(),
      items: [{ ...waiting, connection_wait: { wait_id: 'wait-1', status: 'waiting' } }, behind],
    })
    const { container } = render(
      <ServerMessageQueueProvider controller={queue}>
        <ServerMessageQueuePanel labels={labels} />
      </ServerMessageQueueProvider>,
    )
    const row = (id: string) => {
      const element = container.querySelector<HTMLElement>(`[data-moldy-queue-item="${id}"]`)
      if (!element) throw new Error('Missing queue row ' + id)
      return element
    }
    expect(within(row('input-1')).getByText('연결 기다리는 중')).toBeVisible()
    expect(within(row('input-1')).queryByRole('button', { name: 'Steer' })).toBeNull()
    expect(
      within(row('input-2')).getByText('앞 요청이 연결을 기다리고 있어요. 그다음 차례로 보낼게요.'),
    ).toBeVisible()
    expect(within(row('input-2')).getByRole('button', { name: 'Steer' })).toBeVisible()
  })

  it('shows the connection wait of a queued input as a status that needs a connection (2-7)', () => {
    const queue = controller()
    const [waiting, behind] = queue.getSnapshot().items
    vi.spyOn(queue, 'getSnapshot').mockReturnValue({
      ...queue.getSnapshot(),
      items: [{ ...waiting, connection_wait: { wait_id: 'wait-1', status: 'waiting' } }, behind],
    })
    const { container } = render(
      <ServerMessageQueueProvider controller={queue}>
        <ServerMessageQueuePanel labels={labels} />
      </ServerMessageQueueProvider>,
    )

    const mark = container.querySelector('[data-moldy-queue-connection-wait="input-1"]')
    const chip = mark?.querySelector('[data-status]')
    expect(chip).toHaveAttribute('data-status', 'needs_connection')
    expect(chip).toHaveTextContent('연결 기다리는 중')
  })

  it('marks the inputs held behind a failed input whose retry wait is active (2-4)', () => {
    const queue = controller()
    const [first, second] = queue.getSnapshot().items
    vi.spyOn(queue, 'getSnapshot').mockReturnValue({
      ...queue.getSnapshot(),
      items: [
        { ...first, id: 'input-failed', status: 'failed', run_id: 'run-failed', position: 0 },
        first,
        second,
      ],
    })
    const store = createConnectionWaitStore('conversation-1', () => ({
      onEnded: vi.fn(),
      onGone: vi.fn(),
      restoreText: () => ({ kind: 'restored' }),
    }))
    store.sync(
      connectionWaitListSchema.parse([
        {
          waitId: 'wait-retry',
          targetKind: 'retry',
          status: 'waiting',
          continuation: null,
          lastOutcome: null,
          sourceRunId: 'run-failed',
          inputId: 'input-failed',
          continuationRunId: null,
          requirements: [],
        },
      ]),
    )
    const { container } = render(
      <ServerMessageQueueProvider controller={queue}>
        <ConnectionWaitContext.Provider value={{ store, interruptRunId: null }}>
          <ServerMessageQueuePanel labels={labels} />
        </ConnectionWaitContext.Provider>
      </ServerMessageQueueProvider>,
    )
    for (const id of ['input-1', 'input-2']) {
      const element = container.querySelector<HTMLElement>(`[data-moldy-queue-item="${id}"]`)
      if (!element) throw new Error('Missing queue row ' + id)
      expect(
        within(element).getByText('앞 요청이 연결을 기다리고 있어요. 그다음 차례로 보낼게요.'),
      ).toBeVisible()
    }
    expect(screen.queryByText('연결 기다리는 중')).toBeNull()
  })
})
