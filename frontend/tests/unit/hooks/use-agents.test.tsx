import { renderHook, waitFor, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import {
  usePromptEstimate,
  useAgents,
  useAgentSummaries,
  useAgent,
  useCreateAgent,
  useUpdateAgent,
  useDeleteAgent,
} from '@/lib/hooks/use-agents'
import { agentsApi } from '@/lib/api/agents'
import { mockAgentList, mockAgent, mockAgentSummaryList } from '../../mocks/fixtures'

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  }
  return Wrapper
}

describe('useAgents', () => {
  it('fetches agent list', async () => {
    const { result } = renderHook(() => useAgents(), { wrapper: createWrapper() })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data).toEqual(mockAgentList)
  })

  it('returns loading state initially', () => {
    const { result } = renderHook(() => useAgents(), { wrapper: createWrapper() })
    expect(result.current.isLoading).toBe(true)
  })
})

describe('useAgentSummaries', () => {
  it('fetches lean agent summary list', async () => {
    const { result } = renderHook(() => useAgentSummaries(), { wrapper: createWrapper() })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data).toEqual(mockAgentSummaryList)
  })
})

describe('useAgent', () => {
  it('fetches a single agent by id', async () => {
    const { result } = renderHook(() => useAgent('agent-1'), { wrapper: createWrapper() })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data).toEqual({ ...mockAgent, id: 'agent-1' })
  })

  it('does not fetch when id is empty string', () => {
    const { result } = renderHook(() => useAgent(''), { wrapper: createWrapper() })
    expect(result.current.fetchStatus).toBe('idle')
  })
})

describe('useCreateAgent', () => {
  it('creates an agent and returns response data', async () => {
    const wrapper = createWrapper()
    const { result } = renderHook(() => useCreateAgent(), { wrapper })
    let response: unknown

    await act(async () => {
      response = await result.current.mutateAsync({
        name: 'New Agent',
        system_prompt: 'Test prompt',
        model_id: 'model-1',
      })
    })

    expect(response).toMatchObject({ id: 'agent-new', name: 'New Agent' })
  })
})

describe('useUpdateAgent', () => {
  it('updates an agent and returns response data', async () => {
    const wrapper = createWrapper()
    const { result } = renderHook(() => useUpdateAgent('agent-1'), { wrapper })
    let response: unknown

    await act(async () => {
      response = await result.current.mutateAsync({ name: 'Updated Name' })
    })

    expect(response).toMatchObject({ id: 'agent-1', name: 'Updated Name' })
  })
})

describe('useDeleteAgent', () => {
  it('deletes an agent without error', async () => {
    const wrapper = createWrapper()
    const { result } = renderHook(() => useDeleteAgent(), { wrapper })

    await act(async () => {
      await expect(result.current.mutateAsync('agent-1')).resolves.not.toThrow()
    })
  })
})

it('cancels the preview as soon as the draft changes', async () => {
  const pending = vi
    .spyOn(agentsApi, 'preview')
    .mockImplementation(
      (_id, _draft, _zone, signal?: AbortSignal) =>
        new Promise((_resolve, reject) =>
          signal?.addEventListener('abort', () =>
            reject(new DOMException('Changed', 'AbortError')),
          ),
        ),
    )
  try {
    const { result, rerender } = renderHook((draft) => usePromptEstimate('agent-1', draft), {
      wrapper: createWrapper(),
      initialProps: { system_prompt: 'one' },
    })
    act(() => result.current.mutate({ system_prompt: 'one' }))
    await waitFor(() => expect(result.current.isPending).toBe(true))
    const signal = pending.mock.calls[0]?.[3]
    rerender({ system_prompt: 'two' })
    expect(signal?.aborted).toBe(true)
    await waitFor(() => expect(result.current.isIdle).toBe(true))
    expect(result.current.error).toBeNull()
  } finally {
    pending.mockRestore()
  }
})
