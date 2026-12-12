import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/lib/api/errors'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import {
  queuedInput,
  queueList,
} from '@/lib/chat/message-queue/__tests__/server-message-queue-test-fixtures'

import { useAgUiChatActions } from '../chat-actions'

const mocks = vi.hoisted(() => ({ list: vi.fn(), cancel: vi.fn() }))
vi.mock('@/lib/api/conversation-run-inputs', () => ({
  conversationRunInputsApi: { list: mocks.list },
}))
vi.mock('@/lib/hooks/use-conversation-runs', () => ({
  useCancelConversationRun: () => ({ mutateAsync: mocks.cancel }),
}))

const agent = { readSnapshot: vi.fn(), submitQueuedInput: vi.fn(), retryFailedInput: vi.fn() }
const options = {
  agent,
  conversationId: 'conversation-1',
  activeRunId: null as string | null,
  activePhysicalRunId: null as string | null,
  onClaimedRun: vi.fn(),
}

describe('failed-input retry refused for a connection', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    mocks.list.mockResolvedValue(queueList([]))
  })

  it('does not reconcile and gives the next retry a new request id', async () => {
    const input = queuedInput({ status: 'failed', run_id: 'failed-run' })
    const refusal = new ApiError(409, 'credential_binding_required', 'Connect first', {
      connection: { requirements: [wireRequirement()] },
    })
    agent.retryFailedInput.mockRejectedValueOnce(refusal).mockRejectedValueOnce(refusal)
    const { result } = renderHook(() => useAgUiChatActions(options))

    await act(async () => {
      await expect(result.current.retryFailedInput(input)).rejects.toBe(refusal)
    })
    await act(async () => {
      await expect(result.current.retryFailedInput(input)).rejects.toBe(refusal)
    })
    const [first, second] = agent.retryFailedInput.mock.calls.map(([, requestId]) => requestId)
    expect(first).not.toBe(second)
    expect(agent.readSnapshot).not.toHaveBeenCalled()
  })
})
