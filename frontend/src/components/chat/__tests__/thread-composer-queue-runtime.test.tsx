import {
  AssistantRuntimeProvider,
  useExternalStoreRuntime,
  type QueueItemState,
  type ThreadMessage,
} from '@assistant-ui/react'
import type { PropsWithChildren } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { ThreadComposer } from '../assistant-thread-composer'
import { ServerMessageQueueProvider } from '@/lib/chat/message-queue/server-message-queue-context'
import type {
  ServerMessageQueueController,
  ServerMessageQueueSnapshot,
} from '@/lib/chat/message-queue/server-message-queue-contract'
import { render, screen, userEvent, within } from '../../../../tests/test-utils'

function RunningQueueRuntime({
  children,
  onSteer = vi.fn(),
  onEnqueue = vi.fn(),
}: PropsWithChildren<{
  onSteer?: () => void | Promise<void>
  onEnqueue?: () => void | Promise<void>
}>) {
  const runtime = useExternalStoreRuntime<ThreadMessage>({
    messages: [],
    isRunning: true,
    onNew: async () => undefined,
    queue: {
      items: [],
      steerItems: [],
      enqueue: onEnqueue,
      steer: onSteer,
      move: vi.fn(),
      edit: vi.fn(),
      remove: vi.fn(),
    },
  })

  return <AssistantRuntimeProvider runtime={runtime}>{children}</AssistantRuntimeProvider>
}

const promotedQueueItem: QueueItemState = {
  id: 'input-steer',
  prompt: 'promoted once',
  parts: [{ type: 'text', text: 'promoted once' }],
}

const promotedSnapshot: ServerMessageQueueSnapshot = {
  queuePaused: false,
  items: [
    {
      id: promotedQueueItem.id,
      conversation_id: 'conversation-1',
      run_id: null,
      client_request_id: 'request-steer',
      source: 'chat',
      status: 'pending',
      priority: 100,
      position: 1,
      revision: 2,
      input_payload: { messages: [{ role: 'user', content: promotedQueueItem.prompt }] },
      resource_context: [],
      attachment_ids: [],
      checkpoint_id: null,
      claimed_at: null,
      created_at: '2026-09-06T00:00:00Z',
      updated_at: '2026-09-06T00:00:00Z',
    },
  ],
  lastOperation: {
    kind: 'queued',
    requestId: 'request-steer',
    inputId: promotedQueueItem.id,
  },
  reconciliationError: null,
  rejectedSubmission: null,
}

const promotedController: ServerMessageQueueController = {
  adapter: {
    items: [],
    steerItems: [promotedQueueItem],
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
  getSnapshot: () => promotedSnapshot,
  subscribe: () => () => {},
}

function PromotedQueueRuntime({ children }: PropsWithChildren) {
  const runtime = useExternalStoreRuntime<ThreadMessage>({
    messages: [],
    isRunning: true,
    onNew: async () => undefined,
    queue: promotedController.adapter,
  })

  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ServerMessageQueueProvider controller={promotedController}>
        {children}
      </ServerMessageQueueProvider>
    </AssistantRuntimeProvider>
  )
}

describe('ThreadComposer queue runtime controls', () => {
  it('renders actual Stop and Steer controls for a running public queue runtime', async () => {
    const user = userEvent.setup()
    render(
      <RunningQueueRuntime>
        <ThreadComposer enableMessageQueue enableRunSteer />
      </RunningQueueRuntime>,
    )

    expect(screen.getByRole('button', { name: '중단' })).toBeVisible()
    const steer = screen.getByRole('button', { name: '지금 반영' })
    expect(steer).toBeVisible()
    expect(steer).toHaveAttribute('data-moldy-queue-steer-new')
    expect(steer).toBeDisabled()

    await user.type(screen.getByRole('textbox'), 'steer this message')

    expect(steer).toBeEnabled()
  })

  it('shows that the work will be stopped before applying a new message now', async () => {
    const user = userEvent.setup()
    const onSteer = vi.fn<() => Promise<void>>().mockResolvedValue(undefined)
    render(
      <RunningQueueRuntime onSteer={onSteer}>
        <ThreadComposer enableMessageQueue enableRunSteer />
      </RunningQueueRuntime>,
    )

    await user.type(screen.getByRole('textbox'), 'change direction')
    await user.click(screen.getByRole('button', { name: '지금 반영' }))

    expect(onSteer).not.toHaveBeenCalled()
    // This runtime cannot take the message into the running work: only stopping is offered.
    expect(screen.queryByRole('button', { name: '진행 중인 작업에 반영' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '중단하고 새로 시작' })).toBeVisible()

    await user.click(screen.getByRole('button', { name: '지금 반영 취소' }))
    expect(onSteer).not.toHaveBeenCalled()

    await user.click(screen.getByRole('button', { name: '지금 반영' }))
    await user.click(screen.getByRole('button', { name: '중단하고 새로 시작' }))

    expect(onSteer).toHaveBeenCalledOnce()
  })

  it('waits its turn on Enter and asks before stopping the work on Ctrl+Enter', async () => {
    const user = userEvent.setup()
    const onSteer = vi.fn<() => Promise<void>>().mockResolvedValue(undefined)
    const onEnqueue = vi.fn<() => Promise<void>>().mockResolvedValue(undefined)
    render(
      <RunningQueueRuntime onSteer={onSteer} onEnqueue={onEnqueue}>
        <ThreadComposer enableMessageQueue enableRunSteer />
      </RunningQueueRuntime>,
    )

    await user.type(screen.getByRole('textbox'), 'next request{Enter}')
    expect(onEnqueue).toHaveBeenCalledOnce()
    expect(onSteer).not.toHaveBeenCalled()

    await user.type(screen.getByRole('textbox'), 'change direction{Control>}{Enter}{/Control}')
    expect(onSteer).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: '중단하고 새로 시작' }))
    expect(onSteer).toHaveBeenCalledOnce()
  })

  it('renders a promoted public queue item once without offering steer again', () => {
    render(
      <PromotedQueueRuntime>
        <ThreadComposer enableMessageQueue />
      </PromotedQueueRuntime>,
    )

    const items = document.querySelectorAll<HTMLElement>('[data-moldy-queue-item="input-steer"]')
    expect(items).toHaveLength(1)
    expect(within(items[0]).queryByRole('button', { name: '지금 반영' })).not.toBeInTheDocument()
  })
})
