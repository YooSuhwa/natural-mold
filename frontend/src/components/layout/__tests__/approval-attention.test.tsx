import { it, expect, vi } from 'vitest'
import { render, screen } from '../../../../tests/test-utils'
import { ApprovalAttention } from '../approval-attention'

const state = vi.hoisted(() => ({
  user: 'one',
  org: 'first',
  count: 1,
  clocks: undefined as { id: string; expires_at: string }[] | undefined,
}))

vi.mock('next/navigation', () => ({ usePathname: () => '/' }))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: state.user } }) }))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: { id: state.org } }),
}))
vi.mock('@/lib/providers/org-context-provider', () => ({
  useOrgContext: () => ({ isSwitching: false }),
}))
vi.mock('@/lib/hooks/use-conversations', () => ({ useUnreadChats: () => ({ isSuccess: false }) }))
vi.mock('@/lib/hooks/use-approvals', () => ({
  usePendingApprovalCount: () => ({
    isSuccess: true,
    isFetchedAfterMount: true,
    data: { count: state.count },
  }),
  usePendingClocks: () => state.clocks,
}))

it('keeps the same live announcement through refetches, clears settled requests and isolates account changes', () => {
  const clock = { id: 'first', expires_at: new Date(Date.now() + 180000).toISOString() }
  state.clocks = [clock]
  const tree = () => <ApprovalAttention>{null}</ApprovalAttention>
  const { rerender } = render(tree())
  const status = () => screen.getByRole('status')
  const arrival = status().firstChild
  expect(status()).toHaveTextContent('새 승인 요청이 있어요.')
  state.clocks = undefined
  rerender(tree())
  expect(status().firstChild).toBe(arrival)
  state.clocks = [{ ...clock }]
  rerender(tree())
  expect(status().firstChild).toBe(arrival)
  state.clocks = [{ ...clock, id: 'second' }]
  rerender(tree())
  expect(status()).toHaveTextContent('새 승인 요청이 있어요.')
  expect(status().firstChild).not.toBe(arrival)
  state.clocks = [
    clock,
    { ...clock, id: 'third-in-batch', expires_at: new Date(Date.now() + 40000).toISOString() },
  ]
  rerender(tree())
  expect(status()).toHaveTextContent('기한이 1분 이내로 남았어요.')
  state.clocks = [clock]
  rerender(tree())
  expect(status()).toBeEmptyDOMElement()
  state.clocks = []
  rerender(tree())
  expect(status()).toBeEmptyDOMElement()
  state.clocks = [{ ...clock, id: 'third' }]
  rerender(tree())
  expect(status()).toHaveTextContent('새 승인 요청이 있어요.')
  state.count = 0
  rerender(tree())
  expect(status()).toBeEmptyDOMElement()
  state.count = 1
  for (const scope of ['user', 'org'] as const) {
    state.clocks = [{ ...clock, id: scope }]
    rerender(tree())
    const before = status()
    expect(before).toHaveTextContent('새 승인 요청이 있어요.')
    state.clocks = undefined
    state[scope] = 'new'
    rerender(tree())
    expect(status()).not.toBe(before)
    expect(status()).toBeEmptyDOMElement()
  }
})
