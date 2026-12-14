import { render, screen, userEvent } from '../test-utils'
import UsagePage from '@/app/settings/usage/page'
import budget from '../fixtures/member-usage-limits.json'

vi.mock('next/link', () => ({
  default: ({
    children,
    href,
    ...props
  }: {
    children: React.ReactNode
    href: string
    [key: string]: unknown
  }) => (
    <a href={href} {...props}>
      {children}
    </a>
  ),
}))

const mockLimits = vi.fn()
const mockHistory = vi.fn()

vi.mock('@/lib/hooks/use-my-usage', () => ({
  useMyUsageBudget: () => mockLimits(),
  useMyDailyUsage: (params: unknown) => mockHistory(params),
}))

vi.mock('@/components/usage/spend-line-chart', () => ({
  SpendLineChart: () => <div data-testid="spend-line-chart" />,
}))
vi.mock('@/components/usage/spend-bar-chart', () => ({
  SpendBarChart: () => <div data-testid="spend-bar-chart" />,
}))

describe('UsagePage', () => {
  beforeEach(() => {
    mockLimits.mockReturnValue({ data: undefined, isPending: false })
    mockHistory.mockReturnValue({ data: undefined, isPending: false })
  })

  it.each([7, 30, 90])('requests exactly %i inclusive UTC days', async (days) => {
    render(<UsagePage />)
    if (days !== 30) {
      await userEvent.click(screen.getByTestId('range-preset-select'))
      await userEvent.click(await screen.findByRole('option', { name: `최근 ${days}일` }))
    }
    const request = mockHistory.mock.lastCall?.[0]
    expect(request).toBeDefined()
    const { from, to } = request
    expect(to).toBe(new Date().toISOString().slice(0, 10))
    expect((Date.parse(to) - Date.parse(from)) / 86_400_000 + 1).toBe(days)
  })

  it('renders page header', () => {
    render(<UsagePage />)
    expect(screen.getByText('사용량')).toBeInTheDocument()
  })

  it('renders 4 summary cards (cost / tokens / requests / avg)', () => {
    mockLimits.mockReturnValue({ data: budget, isPending: false })
    render(<UsagePage />)
    for (const text of ['$7.50', '$7.50 남음', '$37.50 남음', '$12.50', '625,000', '25', '$0.50'])
      expect(screen.getByText(text)).toBeVisible()
    expect(screen.getByText(/^청구 월/)).toBeVisible()
    expect(screen.getByText('이번 달 비용')).toBeInTheDocument()
    expect(screen.getByText('이번 달 토큰')).toBeInTheDocument()
    expect(screen.getByText('이번 달 요청')).toBeInTheDocument()
    expect(screen.getByText('평균 비용/요청')).toBeInTheDocument()
  })

  it.each([
    { label: '설정된 한도 없음', amount: null, reason: null },
    { label: '$0.01 미만', amount: '0.00000001', reason: 'shared' },
  ])('shows $label while preserving the zero-usage billing period', ({ label, amount, reason }) => {
    mockLimits.mockReturnValue({
      data: {
        ...budget,
        periods: [],
        available_amount: amount,
        available_reason: reason,
        month_totals: { ...budget.month_totals, cost_usd: '0', total_tokens: 0, request_count: 0 },
      },
    })
    render(<UsagePage />)
    expect(screen.getByText(label)).toBeVisible()
    expect(screen.getByText('$0.00')).toBeVisible()
    expect(screen.getAllByText('0')).toHaveLength(2)
    expect(screen.getByText('—')).toBeVisible()
    expect(screen.getByText(/^청구 월/)).toBeVisible()
  })

  it('keeps recovery distinct from a zero balance when lookup fails', async () => {
    const retry = vi.fn()
    mockLimits.mockReturnValue({ isError: true, retry })
    render(<UsagePage />)
    expect(screen.queryByText('$0.00')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '다시 조회' }))
    expect(retry).toHaveBeenCalledOnce()
  })

  it('shows all reasons and the latest recovery date from the server', () => {
    mockLimits.mockReturnValue({
      data: {
        ...budget,
        is_blocked: true,
        available_amount: '0',
        blocking_reasons: ['week', 'month'],
        recovery: 'reset',
        retry_at: '2027-01-01T00:00:00Z',
      },
    })
    render(<UsagePage />)
    expect(screen.getByRole('status')).toHaveTextContent(/주간 한도.*월간 한도.*2027.*재사용 예상/)
  })

  it('renders filter bar with target-kind / group-by / metric tabs', () => {
    render(<UsagePage />)
    expect(screen.getByTestId('usage-filter-bar')).toBeInTheDocument()
    expect(screen.getByTestId('target-kind-tabs')).toBeInTheDocument()
    expect(screen.getByTestId('group-by-tabs')).toBeInTheDocument()
    expect(screen.getByTestId('metric-tabs')).toBeInTheDocument()
  })

  it('renders chart skeleton while daily aggregate is loading', () => {
    mockHistory.mockReturnValue({ data: undefined, isPending: true })
    const { container } = render(<UsagePage />)
    const skeletons = container.querySelectorAll("[data-slot='skeleton']")
    expect(skeletons.length).toBeGreaterThan(0)
  })

  it('shows empty state when daily entries are empty', () => {
    mockHistory.mockReturnValue({ data: [], isPending: false })
    render(<UsagePage />)
    expect(screen.getAllByText('아직 사용 내역이 없습니다.').length).toBeGreaterThanOrEqual(1)
  })

  it('renders chart when daily entries are present', () => {
    mockHistory.mockReturnValue({
      data: [
        {
          date: '2026-04-30',
          target_kind: 'user',
          target_id: 'u-1',
          target_label: 'me',
          total_tokens_in: 100,
          total_tokens_out: 50,
          total_tokens: 150,
          request_count: 1,
          total_cost_usd: 0.001,
        },
      ],
      isPending: false,
    })
    render(<UsagePage />)
    expect(screen.queryByText('아직 사용 내역이 없습니다.')).not.toBeInTheDocument()
  })
})
