import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { IndependentChatJob } from '@/lib/types/independent-chat-job'
import { conversationRunsApi } from '@/lib/api/conversation-runs'
import { useAgUiChatActions } from '@/lib/ag-ui/chat-actions'
import type { ConversationRun } from '@/lib/types'
import { IndependentJobCancelProvider } from '../independent-job-cancel-provider'

vi.mock('next-intl', () => ({ useTranslations: () => (key: string) => key }))
vi.mock('@/lib/api/conversation-runs', () => ({
  conversationRunsApi: { active: vi.fn(), cancel: vi.fn(), get: vi.fn() },
}))

const running: ConversationRun = {
  id: 'run',
  conversation_id: 'parent',
  agent_id: 'agent',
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
  started_at: null,
  heartbeat_at: null,
  completed_at: null,
  created_at: '',
  updated_at: '',
  metrics: null,
}
const linkedJob: IndependentChatJob = {
  id: 'job',
  parent_agent_id: 'agent',
  parent_conversation_id: 'parent',
  parent_run_id: 'run',
  child_agent_id: 'child',
  child_agent_name: 'researcher',
  child_conversation_id: 'child-chat',
  child_run_id: 'child-run',
  status: 'waiting_for_approval',
}

const agent = {
  readSnapshot: vi.fn(),
  submitQueuedInput: vi.fn(),
  retryFailedInput: vi.fn(),
}
const onClaimedRun = vi.fn()

function Stop({ id }: { id: string }) {
  const { actions } = useAgUiChatActions({
    agent,
    conversationId: id,
    activeRunId: 'public-run',
    activePhysicalRunId: running.id,
    onClaimedRun,
    conversationCommandsEnabled: false,
  })
  return <button onClick={() => void actions.stopActiveRun()}>Stop</button>
}

function mount(jobs: IndependentChatJob[] = [linkedJob]) {
  const client = new QueryClient()
  vi.mocked(conversationRunsApi.active).mockResolvedValue(running)
  vi.mocked(conversationRunsApi.cancel).mockResolvedValue({ ...running, status: 'canceled' })
  const tree = (id: string) => (
    <QueryClientProvider client={client}>
      <IndependentJobCancelProvider conversationId={id} jobs={jobs}>
        <Stop id={id} />
      </IndependentJobCancelProvider>
    </QueryClientProvider>
  )
  const view = render(tree('parent'))
  fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
  return { navigate: () => view.rerender(tree('other')) }
}

afterEach(() => {
  cleanup()
  vi.resetAllMocks()
})

describe('cancel scope for an independent job', () => {
  it.each(['parentOnly', 'withChildren'])(
    'waits for %s before detaching or canceling',
    async (button) => {
      mount()
      const action = await screen.findByRole('button', { name: button })

      expect(conversationRunsApi.cancel).not.toHaveBeenCalled()
      fireEvent.click(action)
      const args = button === 'withChildren' ? ['parent', 'run', true] : ['parent', 'run']
      await waitFor(() => expect(conversationRunsApi.cancel).toHaveBeenCalledWith(...args))
    },
  )
  it('leaves the run active when the choice is dismissed', async () => {
    mount()
    fireEvent.click(await screen.findByRole('button', { name: 'dismiss' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())

    expect(conversationRunsApi.cancel).not.toHaveBeenCalled()
  })
  it('dismisses a pending choice on navigation', async () => {
    const { navigate } = mount()
    await screen.findByRole('alertdialog')
    navigate()
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())

    expect(conversationRunsApi.cancel).not.toHaveBeenCalled()
  })
  it('cannot stop the next run if the original finishes while the dialog is open', async () => {
    mount()
    const action = await screen.findByRole('button', { name: 'withChildren' })
    vi.mocked(conversationRunsApi.active).mockResolvedValue({ ...running, id: 'new' })
    fireEvent.click(action)
    await waitFor(() => expect(conversationRunsApi.active).toHaveBeenCalledOnce())

    expect(conversationRunsApi.cancel).not.toHaveBeenCalled()
  })
  it('does not prompt or cancel jobs belonging to a previous run', async () => {
    mount([{ ...linkedJob, parent_run_id: 'previous' }])
    await waitFor(() => expect(conversationRunsApi.cancel).toHaveBeenCalledWith('parent', 'run'))
    expect(screen.queryByRole('alertdialog')).toBeNull()
  })
})
