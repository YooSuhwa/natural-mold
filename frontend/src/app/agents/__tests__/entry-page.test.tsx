import { cleanup } from '@testing-library/react'
import { act } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '../../../../tests/test-utils'
import messages from '../../../../messages/ko.json'
import AgentPage from '../[agentId]/page'

const { page, router } = vi.hoisted(() => ({
  page: vi.fn(),
  router: { replace: vi.fn() },
}))

vi.mock('next/navigation', () => ({ useRouter: () => router }))
vi.mock('@/lib/api/conversations', () => ({ conversationsApi: { page } }))

const originalUrl = window.location.href
const originalState = window.history.state

afterEach(() => {
  window.history.replaceState(originalState, '', originalUrl)
  vi.clearAllMocks()
})

async function openAgent(path = '/agents/weekly') {
  window.history.replaceState(null, '', path)
  const response = Promise.withResolvers<{ items: { id: string }[] }>()
  page.mockReturnValue(response.promise)
  const params = Promise.resolve({ agentId: 'weekly' })
  await act(async () => {
    render(<AgentPage params={params} />)
  })
  expect(page).toHaveBeenCalledWith('weekly', { limit: 1 })
  return response
}

describe('agent entry', () => {
  it.each([
    { items: [{ id: 'latest' }], target: 'latest' },
    { items: [], target: 'new' },
  ])('opens $target while the user is on the entry page', async ({ items, target }) => {
    const response = await openAgent('/agents/weekly?from=directory')
    await act(async () => response.resolve({ items }))
    expect(router.replace).toHaveBeenCalledExactlyOnceWith(`/agents/weekly/conversations/${target}`)
  })

  it.each([
    { items: [{ id: 'latest' }], destination: '/agents' },
    { items: [], destination: '/agents' },
    { items: [{ id: 'latest' }], destination: '/agents/another' },
  ])(
    'keeps $destination when the old request returns $items before unmount',
    async ({ items, destination }) => {
      const response = await openAgent()
      window.history.replaceState(null, '', destination)
      await act(async () => response.resolve({ items }))
      expect(router.replace).not.toHaveBeenCalled()
    },
  )

  it('ignores a previous visit after the same agent is opened again', async () => {
    const previous = await openAgent()
    cleanup()
    const current = await openAgent()
    await act(async () => previous.resolve({ items: [{ id: 'old' }] }))
    expect(router.replace).not.toHaveBeenCalled()
    await act(async () => current.resolve({ items: [{ id: 'newer' }] }))
    expect(router.replace).toHaveBeenCalledExactlyOnceWith('/agents/weekly/conversations/newer')
  })

  it('reports a failed load only while the user is still at the agent', async () => {
    const response = await openAgent()
    await act(async () => response.reject(new Error('offline')))
    expect(screen.getByText(messages.agent.detail.loadFailed)).toBeVisible()
    expect(router.replace).not.toHaveBeenCalled()
  })

  it('ignores a late error after returning to the list', async () => {
    const response = await openAgent()
    window.history.replaceState(null, '', '/agents')
    await act(async () => response.reject(new Error('offline')))
    expect(screen.queryByText(messages.agent.detail.loadFailed)).not.toBeInTheDocument()
    expect(router.replace).not.toHaveBeenCalled()
  })
})
