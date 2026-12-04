import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { usageApi } from '@/lib/api/usage'
import { useMyDailyUsage, useMyUsageBudget } from '@/lib/hooks/use-my-usage'
import fixture from '../../fixtures/member-usage-limits.json'
import type { MyUsageBudget, UsageDailyEntry } from '@/lib/types/usage'

const scope = vi.hoisted(() => ({ user: 'reader', org: 'org-a', failed: false }))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: scope.user } }) }))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: { id: scope.org }, isError: scope.failed }),
}))

function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>
  }
}

afterEach(() => {
  vi.restoreAllMocks()
  Object.assign(scope, { user: 'reader', org: 'org-a', failed: false })
})

it('discards a balance response for a different active org and retries with the same scope', async () => {
  const read = vi
    .spyOn(usageApi, 'myLimits')
    .mockResolvedValue({ ...fixture, org_id: 'old-org' } as MyUsageBudget)
  const hook = renderHook(() => useMyUsageBudget(), { wrapper: setup() })
  await waitFor(() => expect(hook.result.current.isError).toBe(true))
  expect(hook.result.current.data).toBeUndefined()
  read.mockResolvedValue({ ...fixture, org_id: 'org-a' } as MyUsageBudget)
  await act(async () => {
    await hook.result.current.retry()
  })
  await waitFor(() =>
    expect(hook.result.current.data?.available_amount).toBe(fixture.available_amount),
  )
})

it('hides the old rows during an org switch and hides cached data when identity cannot be read', async () => {
  const a: UsageDailyEntry = {
    date: '2026-12-04',
    target_id: null,
    target_label: null,
    total_tokens_in: 100,
    total_tokens_out: 10,
    total_cost_usd: 12.5,
    request_count: 25,
  }
  let deliver!: (rows: UsageDailyEntry[]) => void
  vi.spyOn(usageApi, 'myDaily')
    .mockResolvedValueOnce([a])
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          deliver = resolve
        }),
    )
  const hook = renderHook(() => useMyDailyUsage({ target_kind: 'user', group_by: 'date' }), {
    wrapper: setup(),
  })
  await waitFor(() => expect(hook.result.current.data?.[0].total_cost_usd).toBe(12.5))
  scope.org = 'org-b'
  hook.rerender()
  expect(hook.result.current.data).toBeUndefined()
  await act(async () => deliver([{ ...a, total_cost_usd: 9 }]))
  await waitFor(() => expect(hook.result.current.data?.[0].total_cost_usd).toBe(9))
  scope.failed = true
  hook.rerender()
  expect(hook.result.current.data).toBeUndefined()
  expect(hook.result.current.isError).toBe(true)
  scope.user = ''
  hook.rerender()
  expect(hook.result.current.data).toBeUndefined()
})
