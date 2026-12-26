import { afterEach, expect, it, vi } from 'vitest'
import { render, screen, within } from '../../../../tests/test-utils'
import limits from '../../../../tests/fixtures/member-usage-limits.json'
import * as client from '@/lib/api/client'
import { Directory } from '../search'

const load = vi.hoisted(() => vi.fn())
vi.mock('@/lib/hooks/use-my-usage', () => ({ useMyUsageBudget: load }))
afterEach(() => vi.restoreAllMocks())

function browse(data: unknown, isError = false) {
  load.mockReturnValue({ data, isError })
  vi.spyOn(client, 'apiFetch').mockResolvedValue({ items: [], next_cursor: null })
  render(<Directory orgId={limits.org_id} owner="user" conversation={null} />)
}

it('shows remaining USD percentages and monthly tokens with independent reset dates', () => {
  const [week, month] = limits.periods
  browse({
    ...limits,
    is_blocked: true,
    available_amount: '0',
    available_reason: 'week',
    blocking_reasons: ['week'],
    recovery: 'reset',
    retry_at: week.resets_at,
    periods: [
      { ...week, used: week.limit, remaining: '0' },
      { ...month, limit: '37.50', remaining: '25' },
    ],
  })
  const region = screen.getByRole('region', { name: '이 조직에서 남은 내 예산' })
  expect(region).toHaveTextContent('0.0%')
  expect(region).toHaveTextContent('66.7%')
  expect(region).toHaveTextContent('625,000')
  expect(region).toHaveTextContent('이번 달 토큰')
  expect(region).toHaveTextContent('이번 달 비용')
  expect(within(region).getAllByText(/갱신/)).toHaveLength(2)
  expect(within(region).getByRole('status')).toHaveTextContent('재사용 예상')
  expect(screen.getByRole('link', { name: '내 사용량' })).toHaveAttribute('href', '/settings/usage')
})

it('does not turn a shared cap or a zero limit into a percentage or guess the retry date', () => {
  browse({
    ...limits,
    available_reason: 'shared',
    available_amount: '0',
    is_blocked: true,
    blocking_reasons: ['shared', 'week'],
    recovery: 'policy_change',
    retry_at: null,
    periods: [{ ...limits.periods[0], limit: '0', remaining: '0' }],
  })
  const region = screen.getByRole('region', { name: '이 조직에서 남은 내 예산' })
  expect(region).toHaveTextContent('$0.00')
  expect(region).not.toHaveTextContent(/%|재사용 예상|설정된 한도 없음/)
  expect(region).toHaveTextContent('625,000')
})

it('distinguishes an absent retry time from a policy lock', () => {
  browse({
    ...limits,
    is_blocked: true,
    available_amount: '0',
    blocking_reasons: ['shared'],
    periods: [],
    recovery: 'reset',
    retry_at: null,
  })
  const region = screen.getByRole('region', { name: '이 조직에서 남은 내 예산' })
  expect(region).toHaveTextContent('재사용 시각을 아직 알 수 없어요')
  expect(region).not.toHaveTextContent(/%|관리자가|재사용 예상/)
})

it('keeps an unbounded monthly total without inventing a spending or token ratio', () => {
  browse({ ...limits, periods: [], available_amount: null, available_reason: null })
  const region = screen.getByRole('region', { name: '이 조직에서 남은 내 예산' })
  expect(region).toHaveTextContent('설정된 한도 없음')
  expect(region).toHaveTextContent('625,000')
  expect(region).not.toHaveTextContent('%')
})

it('keeps navigation available after a failed budget read and discards stale amounts', () => {
  browse(limits, true)
  expect(screen.getByRole('alert')).toHaveTextContent('사용량을 불러오지 못했어요.')
  expect(screen.getByRole('link', { name: '승인 요청' })).toHaveAttribute('href', '/approvals')
  expect(screen.queryByText(/625,000|\$0.00|설정된 한도 없음/)).toBeNull()
})

it('does not attribute a shared company lock to the organization alone', () => {
  browse({
    ...limits,
    is_blocked: true,
    available_amount: '0',
    available_reason: 'shared',
    blocking_reasons: ['shared'],
    periods: [],
    recovery: 'policy_change',
    retry_at: null,
  })
  const region = screen.getByRole('region', { name: '이 조직에서 남은 내 예산' })
  expect(within(region).getByRole('status')).toHaveTextContent('회사 또는 조직 예산 소진')
  expect(region).not.toHaveTextContent('%')
})

it.each([
  ['0.21000000', '20.00000000', '1.1%'],
  ['0.20999999', '20.00000000', '1.0%'],
  ['0.35000000', '100.00000000', '0.4%'],
  ['1E-8', '2E-8', '50.0%'],
  ['0E-8', '1.00', '0.0%'],
])('matches the decimal tool ratio for %s remaining out of %s', (remaining, limit, expected) => {
  browse({
    ...limits,
    periods: [{ ...limits.periods[0], limit, remaining }],
  })
  const region = screen.getByRole('region', { name: '이 조직에서 남은 내 예산' })
  expect(region).toHaveTextContent(expected)
})

it('distinguishes a pending booking from the settled spend and remaining balance', () => {
  const month = limits.periods[1]
  browse({
    ...limits,
    periods: [{ ...month, held: '2.50000000', remaining: '35.00' }],
    available_amount: '35.00',
    available_reason: 'month',
  })
  const region = screen.getByRole('region', { name: '이 조직에서 남은 내 예산' })
  expect(region).toHaveTextContent('사용 중 $2.50')
  expect(region).toHaveTextContent('$12.50 사용')
  expect(region).toHaveTextContent('$35.00')
})
