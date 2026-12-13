import { render, screen } from '../test-utils'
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
  it('renders model display names when data is loaded', () => {
    mockUseModels.mockReturnValue({ data: modelsWithNewFields, isLoading: false })
    render(<ModelsPage />)
    expect(screen.getByText('GPT-4o')).toBeInTheDocument()
    expect(screen.getByText('Claude Sonnet 4')).toBeInTheDocument()
  })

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
