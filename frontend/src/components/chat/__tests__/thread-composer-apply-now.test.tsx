import {
  AssistantRuntimeProvider,
  useExternalStoreRuntime,
  type ThreadMessage,
} from '@assistant-ui/react'
import type { PropsWithChildren } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ThreadComposer } from '../assistant-thread-composer'
import { ChatConversationContext } from '../conversation-context'
import { conversationRunsApi } from '@/lib/api/conversation-runs'
import { conversationRunSteersApi } from '@/lib/api/conversation-run-steers'
import { CHAT_RUNNING_ENTER, CHAT_STEER } from '@/lib/hooks/use-feature-settings'
import type { ConversationRun } from '@/lib/types'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'

const settings = vi.hoisted(() => ({ mine: vi.fn() }))

vi.mock('@/lib/api/conversation-runs')
vi.mock('@/lib/api/conversation-run-steers')
vi.mock('@/lib/api/feature-settings', () => ({ featureSettingsApi: settings }))

const conversationId = 'conversation-A'
const onSteer = vi.fn()
const onEnqueue = vi.fn()

function Running({ children }: PropsWithChildren) {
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
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ChatConversationContext.Provider value={conversationId}>
        {children}
      </ChatConversationContext.Provider>
    </AssistantRuntimeProvider>
  )
}

function mine(steer: boolean, enter: 'queue' | 'steer' = 'queue') {
  const state = { blocked_by: null, reason: null }
  return {
    settings: [
      { key: CHAT_STEER, value: steer, source: 'company', choices: [false, true], ...state },
      {
        key: CHAT_RUNNING_ENTER,
        value: enter,
        source: 'user',
        choices: ['queue', 'steer'],
        ...state,
      },
    ].map((item) => ({ ...item, editable: item.key === CHAT_RUNNING_ENTER })),
  }
}

async function composer(queue = true, steer = true) {
  render(
    <Running>
      <ThreadComposer enableMessageQueue={queue} enableRunSteer={steer} />
    </Running>,
  )
  await waitFor(() => expect(settings.mine).toHaveBeenCalled())
  return screen.getByRole('textbox')
}

beforeEach(() => {
  vi.resetAllMocks()
  settings.mine.mockResolvedValue(mine(true))
  vi.mocked(conversationRunsApi.active).mockResolvedValue({
    id: 'run-A',
    conversation_id: conversationId,
    status: 'running',
    cancel_requested_at: null,
  } as ConversationRun)
  vi.mocked(conversationRunSteersApi.list).mockResolvedValue([])
  vi.mocked(conversationRunSteersApi.submit).mockImplementation(async (id, request) => ({
    id: 'steer-A',
    conversation_id: id,
    run_id: request.runId,
    client_request_id: request.requestId,
    sequence: 1,
    text: request.text,
    status: 'pending',
    created_at: '2026-11-28T00:00:00Z',
    applied_at: null,
    queued_input_id: null,
    attachment_ids: [],
    resources: [],
  }))
})

describe('지금 반영', () => {
  it('gives the message to the running work on Ctrl+Enter without stopping it', async () => {
    const user = userEvent.setup()
    const input = await composer()

    await user.type(input, '국내 사례만')
    await waitFor(() => expect(conversationRunsApi.active).toHaveBeenCalled())
    await waitFor(async () => {
      await user.keyboard('{Control>}{Enter}{/Control}')
      expect(conversationRunSteersApi.submit).toHaveBeenCalledOnce()
    })

    expect(vi.mocked(conversationRunSteersApi.submit).mock.calls[0]).toEqual([
      conversationId,
      expect.objectContaining({ runId: 'run-A', text: '국내 사례만' }),
    ])
    expect(onSteer).not.toHaveBeenCalled()
    expect(onEnqueue).not.toHaveBeenCalled()
    await waitFor(() => expect(input).toHaveValue(''))
  })

  it('sends to the active run with the queue disabled and keeps restart unavailable', async () => {
    const user = userEvent.setup()
    const input = await composer(false, true)
    await user.type(input, '국내 사례만')
    await user.click(await screen.findByRole('button', { name: '지금 반영' }))
    const sameRun = await screen.findByRole('button', { name: '진행 중인 작업에 반영' })
    await waitFor(() => expect(sameRun).toBeEnabled())
    expect(screen.queryByRole('button', { name: '중단하고 새로 시작' })).toBeNull()
    await user.click(sameRun)
    expect(conversationRunSteersApi.submit).toHaveBeenCalledOnce()
    expect(onEnqueue).not.toHaveBeenCalled()
    expect(onSteer).not.toHaveBeenCalled()
  })

  it('keeps the draft on both Enter shortcuts when queue and steer are disabled', async () => {
    const user = userEvent.setup()
    const input = await composer(false, false)
    await user.type(input, '다음 요청{Enter}{Control>}{Enter}{/Control}')
    expect(input).toHaveValue('다음 요청')
    expect(conversationRunSteersApi.submit).not.toHaveBeenCalled()
    expect(onEnqueue).not.toHaveBeenCalled()
    expect(onSteer).not.toHaveBeenCalled()
  })

  it('offers both ways from the button when the running work can take the message', async () => {
    const user = userEvent.setup()
    const input = await composer()

    await user.type(input, '국내 사례만')
    await user.click(screen.getByRole('button', { name: '지금 반영' }))
    const sameRun = await screen.findByRole('button', { name: '진행 중인 작업에 반영' })
    await waitFor(() => expect(sameRun).toBeEnabled())
    expect(screen.getByRole('button', { name: '중단하고 새로 시작' })).toBeVisible()
    await user.click(sameRun)

    expect(conversationRunSteersApi.submit).toHaveBeenCalledOnce()
    expect(onSteer).not.toHaveBeenCalled()
  })

  it('stops the work only after saying so when the feature is off', async () => {
    settings.mine.mockResolvedValue(mine(false))
    const user = userEvent.setup()
    const input = await composer()

    await user.type(input, '국내 사례만{Control>}{Enter}{/Control}')

    expect(conversationRunSteersApi.submit).not.toHaveBeenCalled()
    expect(onSteer).not.toHaveBeenCalled()
    expect(screen.queryByRole('button', { name: '진행 중인 작업에 반영' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '중단하고 새로 시작' }))
    expect(onSteer).toHaveBeenCalledOnce()
  })

  it('does not offer to stop the work on a second press while the first is on its way', async () => {
    const user = userEvent.setup()
    let arrive: (() => void) | undefined
    const submit = vi.mocked(conversationRunSteersApi.submit)
    const answer = submit.getMockImplementation()
    if (!answer) throw new Error('missing default steer response')
    submit.mockImplementation(async (id, request) => {
      await new Promise<void>((resolve) => {
        arrive = resolve
      })
      return answer(id, request)
    })
    const input = await composer()

    await user.type(input, '국내 사례만')
    await waitFor(async () => {
      await user.keyboard('{Control>}{Enter}{/Control}')
      expect(submit).toHaveBeenCalledOnce()
    })
    await user.keyboard('{Control>}{Enter}{/Control}{Enter}')

    expect(screen.queryByRole('button', { name: '중단하고 새로 시작' })).not.toBeInTheDocument()
    expect(onSteer).not.toHaveBeenCalled()
    expect(submit).toHaveBeenCalledOnce()
    arrive?.()
    await waitFor(() => expect(input).toHaveValue(''))
  })

  it('preselects nothing while it is still finding out whether the work can take it', async () => {
    vi.mocked(conversationRunsApi.active).mockReturnValue(new Promise(() => {}))
    const user = userEvent.setup()
    const input = await composer()

    await user.type(input, '국내 사례만{Control>}{Enter}{/Control}')

    const restart = await screen.findByRole('button', { name: '중단하고 새로 시작' })
    expect(restart).not.toHaveFocus()
    expect(screen.getByRole('button', { name: '진행 중인 작업에 반영' })).toBeDisabled()
    await user.keyboard('{Enter}')
    expect(onSteer).not.toHaveBeenCalled()
  })

  it('does nothing on an empty message', async () => {
    const user = userEvent.setup()
    const input = await composer()

    await user.click(input)
    await user.keyboard('{Control>}{Enter}{/Control}')

    expect(screen.queryByRole('button', { name: '중단하고 새로 시작' })).not.toBeInTheDocument()
    expect(conversationRunSteersApi.submit).not.toHaveBeenCalled()
    expect(onSteer).not.toHaveBeenCalled()
  })

  it('follows the user who prefers Enter to apply now', async () => {
    settings.mine.mockResolvedValue(mine(true, 'steer'))
    const user = userEvent.setup()
    const input = await composer()
    await waitFor(async () => expect(await settings.mine.mock.results[0].value).toBeTruthy())

    await user.type(input, '다음 요청{Control>}{Enter}{/Control}')
    expect(onEnqueue).toHaveBeenCalledOnce()

    await user.type(input, '국내 사례만')
    await waitFor(async () => {
      await user.keyboard('{Enter}')
      expect(conversationRunSteersApi.submit).toHaveBeenCalledOnce()
    })
    expect(onSteer).not.toHaveBeenCalled()
  })
})
