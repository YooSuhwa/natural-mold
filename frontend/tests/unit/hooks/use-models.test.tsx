import { renderHook, waitFor, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { agentsApi } from '@/lib/api/agents'
import { useAgents } from '@/lib/hooks/use-agents'
import { useModels, useCreateModel, useDeleteModel } from '@/lib/hooks/use-models'
import { mockModelList } from '../../mocks/fixtures'

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  }
  return Wrapper
}

describe('useModels', () => {
  it('fetches model list', async () => {
    const { result } = renderHook(() => useModels(), { wrapper: createWrapper() })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data).toEqual(mockModelList)
  })

  it('returns loading state initially', () => {
    const { result } = renderHook(() => useModels(), { wrapper: createWrapper() })
    expect(result.current.isLoading).toBe(true)
  })
})

describe('useCreateModel', () => {
  it('creates a model and returns response', async () => {
    const wrapper = createWrapper()
    const { result } = renderHook(() => useCreateModel(), { wrapper })
    let response: unknown

    await act(async () => {
      response = await result.current.mutateAsync({
        provider: 'openai',
        model_name: 'gpt-4o-mini',
        display_name: 'GPT-4o Mini',
      })
    })

    expect(response).toMatchObject({ id: 'model-new', provider: 'openai' })
  })
})

describe('useDeleteModel', () => {
  it('deletes a model without error', async () => {
    const wrapper = createWrapper()
    const { result } = renderHook(() => useDeleteModel(), { wrapper })

    await act(async () => {
      await expect(result.current.mutateAsync('model-1')).resolves.not.toThrow()
    })
  })

  it('reads the agents that could fall back to it again', async () => {
    const list = vi.spyOn(agentsApi, 'list').mockResolvedValue([])
    const { result } = renderHook(() => [useAgents(), useDeleteModel()] as const, {
      wrapper: createWrapper(),
    })
    await waitFor(() => expect(result.current[0].isSuccess).toBe(true))
    await act(() => result.current[1].mutateAsync('model-1'))
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2))
    list.mockRestore()
  })
})
