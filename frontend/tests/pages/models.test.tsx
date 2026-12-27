import { http, HttpResponse } from 'msw'
import { NextIntlClientProvider } from 'next-intl'
import en from '../../messages/en.json'
import ko from '../../messages/ko.json'
import type { HealthSummaryEntry } from '@/lib/types/health'
import { server } from '../setup'
import { render, screen, userEvent, waitFor, within } from '../test-utils'
import ModelsPage from '@/app/settings/models/page'
import { mockModelList } from '../mocks/fixtures'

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

const mockUseModels = vi.fn()

vi.mock('@/lib/auth/session', () => ({
  useSession: () => ({ data: { id: 'op', is_super_user: true } }),
}))
const mockDeleteModel = vi.fn()

vi.mock('@/lib/hooks/use-models', () => ({
  useModels: (options: unknown) => mockUseModels(options),
  useUpdateModel: () => ({
    mutate: vi.fn(),
    mutateAsync: vi.fn(),
    isPending: false,
  }),
  useDeleteModel: () => ({
    mutate: mockDeleteModel,
    isPending: false,
  }),
}))

vi.mock('@/lib/hooks/use-providers', () => ({
  useProviders: () => ({ data: [], isLoading: false }),
  useDeleteProvider: () => ({ mutate: vi.fn(), isPending: false }),
}))

vi.mock('@/components/model/provider-card', () => ({
  ProviderCard: () => <div data-testid="provider-card" />,
}))

vi.mock('@/components/model/provider-form', () => ({
  ProviderForm: () => null,
}))

vi.mock('@/components/model/model-add-dialog', () => ({
  ModelAddDialog: () => null,
}))

vi.mock('@/components/model/model-detail-modal', () => ({
  ModelDetailModal: () => null,
}))

vi.mock('@/components/ui/dialog', () => ({
  Dialog: ({ children, open }: { children: React.ReactNode; open?: boolean }) => (
    <div data-testid="dialog" data-open={open}>
      {children}
    </div>
  ),
  DialogContent: ({ children }: { children: React.ReactNode }) => (
    <div data-testid="dialog-content">{children}</div>
  ),
  DialogHeader: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  DialogTitle: ({ children }: { children: React.ReactNode }) => <h2>{children}</h2>,
  DialogDescription: ({ children }: { children: React.ReactNode }) => <p>{children}</p>,
  DialogFooter: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
}))

vi.mock('@/components/ui/alert-dialog', () => ({
  AlertDialog: ({ children, open }: { children: React.ReactNode; open?: boolean }) => (
    <div data-testid="alert-dialog" data-open={open}>
      {children}
    </div>
  ),
  AlertDialogContent: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  AlertDialogHeader: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  AlertDialogTitle: ({ children }: { children: React.ReactNode }) => <h2>{children}</h2>,
  AlertDialogDescription: ({ children }: { children: React.ReactNode }) => <p>{children}</p>,
  AlertDialogFooter: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  AlertDialogAction: ({
    children,
    onClick,
  }: {
    children: React.ReactNode
    onClick?: () => void
    variant?: string
  }) => <button onClick={onClick}>{children}</button>,
  AlertDialogCancel: ({ children }: { children: React.ReactNode }) => <button>{children}</button>,
}))

vi.mock('@/components/ui/select', () => ({
  Select: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  SelectTrigger: ({ children }: { children: React.ReactNode }) => <button>{children}</button>,
  SelectValue: ({ placeholder }: { placeholder?: string }) => <span>{placeholder}</span>,
  SelectContent: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  SelectItem: ({ children, value }: { children: React.ReactNode; value: string }) => (
    <div data-value={value}>{children}</div>
  ),
}))

const modelsWithNewFields = mockModelList.map((m) => ({
  ...m,
  provider_id: `provider-${m.provider}`,
  provider_name: m.provider === 'openai' ? 'OpenAI' : 'Anthropic',
  context_window: null,
  max_output_tokens: null,
  input_modalities: null,
  output_modalities: null,
  supports_vision: null,
  supports_function_calling: null,
  supports_reasoning: null,
  agent_count: 0,
}))

describe('ModelsPage', () => {
  beforeEach(() => {
    mockUseModels.mockReturnValue({ data: undefined, isLoading: false })
  })

  it('renders page header with title + 새 모델 action', () => {
    render(<ModelsPage />)
    expect(screen.getByText('모델')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /새 모델/ })).toBeInTheDocument()
  })

  it('shows empty state when no models', () => {
    mockUseModels.mockReturnValue({ data: [], isLoading: false })
    render(<ModelsPage />)
    expect(screen.getByText('아직 모델이 없어요')).toBeInTheDocument()
  })

  it('does not mistake a failed query for an empty catalog', () => {
    mockUseModels.mockReturnValue({ isError: true, error: new Error('private error') })
    render(<ModelsPage />)
    expect(screen.getByRole('alert')).toBeInTheDocument()
    expect(screen.queryByText('아직 모델이 없어요')).not.toBeInTheDocument()
    expect(screen.queryByText('private error')).not.toBeInTheDocument()
  })
  it('omits empty measurements but keeps the check action', () => {
    mockUseModels.mockReturnValue({
      data: modelsWithNewFields.map((m) => ({ ...m, rankings: null, context_window: null })),
      isLoading: false,
    })
    render(<ModelsPage />)
    expect(screen.queryByRole('columnheader', { name: /벤치마크|컨텍스트|^상태$/ })).toBeNull()
    expect(screen.getAllByRole('button', { name: /상태 확인/ }).length).toBeGreaterThan(0)
  })
  it.each([null, '2026-01-01T07:00:00Z'])(
    'shows the model exclusion, retries a stale reset and clears the right row with last check %s',
    async (checkedAt) => {
      mockUseModels.mockReturnValue({ data: modelsWithNewFields, isLoading: false })
      const [first, other] = modelsWithNewFields
      const endpoint = '*/api/health/models'
      let version = 'initial'
      let recovered = false
      const snapshot = (id: string): HealthSummaryEntry => ({
        target_id: id,
        target_kind: 'model',
        checked_at: checkedAt,
        status: checkedAt ? 'healthy' : null,
        latency_ms: checkedAt ? 20 : null,
        error_kind: null,
        error_message: null,
        live_state: 'closed',
      })
      server.use(
        http.get(endpoint, () =>
          HttpResponse.json([
            snapshot(other.id),
            {
              ...snapshot(first.id),
              live_state: recovered ? 'closed' : 'open',
              open_until: recovered
                ? null
                : version === 'initial'
                  ? '2026-01-01T09:01:00Z'
                  : '2026-01-01T09:03:00Z',
              last_error_kind: recovered ? null : 'timeout',
              health_version: version,
            },
          ]),
        ),
        http.post(endpoint + '/' + first.id + '/reset', ({ request }) => {
          if (request.headers.get('If-Match') !== JSON.stringify(version)) {
            return new HttpResponse(null, { status: 400 })
          }
          if (version === 'initial') {
            version = 'newer'
            return HttpResponse.json({ error: { code: 'stale_version' } }, { status: 409 })
          }
          recovered = true
          return new HttpResponse(null, { status: 204 })
        }),
      )
      render(
        <NextIntlClientProvider locale="ko" timeZone="Asia/Seoul" messages={ko}>
          <ModelsPage />
        </NextIntlClientProvider>,
      )
      const row = () => within(screen.getByRole('row', { name: /GPT-4o/ }))
      const reset = () => row().getByRole('button', { name: '제외 해제' })
      expect(await screen.findByRole('columnheader', { name: '상태' })).toBeVisible()
      expect(row().getByText('일시 제외')).toBeVisible()
      expect(row().getByText(/6:01:00부터 다시 시도/)).toBeVisible()
      const otherRow = within(screen.getByRole('row', { name: /Claude Sonnet 4/ }))
      expect(otherRow.queryByText('일시 제외')).not.toBeInTheDocument()
      expect(otherRow.queryByRole('button', { name: '제외 해제' })).not.toBeInTheDocument()
      await userEvent.click(reset())
      expect(await screen.findByText(/6:03:00부터 다시 시도/)).toBeVisible()
      expect(row().queryByText(/6:01:00부터 다시 시도/)).not.toBeInTheDocument()
      await userEvent.click(reset())
      await waitFor(() => expect(row().queryByText('일시 제외')).not.toBeInTheDocument())
      expect(recovered).toBe(true)
      expect(row().queryByRole('button', { name: '제외 해제' })).not.toBeInTheDocument()
      expect(row().queryByText(/다시 시도/)).not.toBeInTheDocument()
      if (checkedAt) {
        expect(row().getByText('정상')).toBeVisible()
      } else {
        expect(screen.queryByRole('columnheader', { name: '상태' })).not.toBeInTheDocument()
      }
    },
  )

  it('shows a live probe without a reset action when the viewer lacks a health version', async () => {
    mockUseModels.mockReturnValue({ data: modelsWithNewFields, isLoading: false })
    server.use(
      http.get('*/api/health/models', () =>
        HttpResponse.json([
          {
            target_kind: 'model',
            target_id: modelsWithNewFields[0].id,
            status: null,
            checked_at: null,
            live_state: 'half_open',
            health_version: null,
          },
        ]),
      ),
    )
    render(<ModelsPage />)
    expect(await screen.findByText('연결 복구 확인 중')).toBeVisible()
    const row = within(screen.getByRole('row', { name: /GPT-4o/ }))
    expect(row.queryByRole('button', { name: '제외 해제' })).not.toBeInTheDocument()
    expect(row.queryByText(/다시 시도/)).not.toBeInTheDocument()
  })

  it('renders model display names when data is loaded', () => {
    mockUseModels.mockReturnValue({ data: modelsWithNewFields, isLoading: false })
    render(<ModelsPage />)
    expect(screen.getByText('GPT-4o')).toBeInTheDocument()
    expect(screen.getByText('Claude Sonnet 4')).toBeInTheDocument()
  })

  it.each([
    {
      locale: 'ko',
      messages: ko,
      retirement: '2040-01-31 종료',
      read: '캐시 읽기',
      write: '캐시 쓰기',
    },
    {
      locale: 'en',
      messages: en,
      retirement: 'Retires 2040-01-31',
      read: 'Cache read',
      write: 'Cache write',
    },
  ])(
    'shows retirement, cache prices and current company usage together in $locale',
    ({ locale, messages, retirement, read, write }) => {
      mockUseModels.mockReturnValue({
        data: [
          {
            ...modelsWithNewFields[0],
            retires_on: '2040-01-31',
            cost_per_cache_read_token: 0,
            cost_per_cache_write_token: 0.0000025,
            agent_count_scope: 'company',
            agent_count: 17,
          },
          modelsWithNewFields[1],
        ],
        isLoading: false,
      })
      render(
        <NextIntlClientProvider locale={locale} messages={messages}>
          <ModelsPage />
        </NextIntlClientProvider>,
      )
      const retiring = within(screen.getByRole('row', { name: /GPT-4o/ }))
      expect(retiring.getByText(retirement)).toBeVisible()
      expect(retiring.getByText(read).parentElement).toHaveTextContent('$0 / 1M')
      expect(retiring.getByText(write).parentElement).toHaveTextContent('$2.5 / 1M')
      expect(retiring.getByRole('cell', { name: '17' })).toBeVisible()
      const older = within(screen.getByRole('row', { name: /Claude Sonnet 4/ }))
      expect(older.queryByText(retirement)).not.toBeInTheDocument()
      expect(older.queryByText(read)).not.toBeInTheDocument()
      expect(older.queryByText(write)).not.toBeInTheDocument()
    },
  )

  it('uses compact pricing and action columns to avoid horizontal overflow', () => {
    mockUseModels.mockReturnValue({ data: modelsWithNewFields, isLoading: false })
    render(<ModelsPage />)

    expect(screen.getByRole('columnheader', { name: /단가/ })).toBeInTheDocument()
    expect(screen.queryByRole('columnheader', { name: '입력 단가' })).not.toBeInTheDocument()
    expect(screen.queryByRole('columnheader', { name: '출력 단가' })).not.toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: /상태 확인/ })[0]).toHaveClass('px-2')
  })

  it('asks for every model kind and badges embedding models with their dimensions (Q14)', () => {
    mockUseModels.mockReturnValue({
      data: [
        ...modelsWithNewFields,
        {
          ...modelsWithNewFields[0],
          id: 'model-embed',
          model_name: 'text-embedding-3-large',
          display_name: 'Embedding Large',
          kind: 'embedding',
          embedding_dimensions: 1024,
          is_default: false,
        },
      ],
      isLoading: false,
    })
    render(<ModelsPage />)

    expect(mockUseModels).toHaveBeenCalledWith(
      expect.objectContaining({ includeHidden: true, kind: 'all' }),
    )
    const badges = screen.getAllByTestId('model-kind-badge').map((badge) => badge.textContent)
    expect(badges).toEqual(['대화', '대화', '임베딩 · 1024차원'])
  })
})
