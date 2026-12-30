import { render, screen, userEvent, waitFor, within } from '../../test-utils'
import { ApiError } from '@/lib/api/client'
import { ModelAddDialog } from '@/components/model/model-add-dialog'
import { ModelEditDialog } from '@/components/model/model-edit-dialog'
import { hasChatOutput, resolveCredentialForModel } from '@/lib/utils/credential-resolution'
import { mockCredential, mockModel } from '../../mocks/fixtures'

const hooks = vi.hoisted(() => ({
  create: vi.fn(),
  update: vi.fn(),
  agents: vi.fn(),
  discover: vi.fn(),
  test: vi.fn(),
}))

vi.mock('@/lib/hooks/use-agents', () => ({ useAgents: hooks.agents }))
vi.mock('@/lib/hooks/use-models', () => ({
  useCreateModel: () => ({ mutateAsync: hooks.create, isPending: false }),
  useUpdateModel: () => ({ mutateAsync: hooks.update, isPending: false }),
  useDeleteModel: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useDiscoverModels: () => ({ mutateAsync: hooks.discover, isPending: false }),
  useTestModel: () => ({ mutateAsync: hooks.test, isPending: false }),
}))
vi.mock('@/lib/hooks/use-credentials', () => ({
  useCredentials: () => ({
    data: [{ id: 'cred-1', name: 'OpenAI 키', definition_key: 'openai' }],
  }),
  useCredentialTypes: () => ({
    data: [{ key: 'openai', category: 'llm', display_name: 'OpenAI' }],
  }),
}))
vi.mock('@/lib/hooks/use-health', () => ({
  useModelHealth: () => ({ data: [] }),
  useRunHealthCheck: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))
vi.mock('@/components/shared/health-history-chart', () => ({ HealthHistoryChart: () => null }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

async function chooseKind(name: string) {
  await userEvent.click(screen.getByTestId('model-add-kind-trigger'))
  await userEvent.click(await screen.findByRole('option', { name }))
}

describe('model kind selector (Q14)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    hooks.agents.mockReturnValue({ data: [] })
    hooks.create.mockResolvedValue(mockModel)
    hooks.update.mockResolvedValue(mockModel)
    hooks.discover.mockResolvedValue([])
  })

  it('preserves zero cache rates, maps per-million prices and selects another visible chat model', async () => {
    const retiring = {
      ...mockModel,
      cost_per_cache_read_token: 0,
      cost_per_cache_write_token: 0.000002,
      version: '"m1"',
      retires_on: '2030-01-01',
    }
    render(
      <ModelEditDialog
        model={retiring}
        models={[
          retiring,
          { ...mockModel, id: 'next', display_name: '다음 모델' },
          { ...mockModel, id: 'hidden', is_visible: false, display_name: '숨긴 모델' },
        ]}
        open
        onOpenChange={vi.fn()}
      />,
    )
    expect(screen.getByLabelText(/캐시 읽기/)).toHaveValue(0)
    const write = screen.getByLabelText(/캐시 쓰기/)
    expect(write).toHaveValue(2)
    await userEvent.clear(write)
    await userEvent.type(write, '3')
    expect(screen.getByLabelText('종료일')).toHaveValue('2030-01-01')
    const replacement = screen.getByLabelText('대체 모델')
    expect(within(replacement).queryByText(/숨긴 모델/)).not.toBeInTheDocument()
    await userEvent.selectOptions(replacement, 'next')
    await userEvent.click(screen.getByRole('button', { name: '변경사항 저장' }))
    await waitFor(() =>
      expect(hooks.update).toHaveBeenCalledWith({
        id: retiring.id,
        version: '"m1"',
        data: expect.objectContaining({
          cost_per_cache_read_token: 0,
          cost_per_cache_write_token: 0.000003,
          retires_on: '2030-01-01',
          successor_model_id: 'next',
        }),
      }),
    )
  })

  it('links only visible agent settings for a retiring model and its fallback users', async () => {
    hooks.agents.mockReturnValue({
      data: [
        {
          id: 'first',
          name: '주 모델',
          model: { id: mockModel.id },
          my_permissions: ['can_view_config'],
        },
        {
          id: 'second',
          name: '예비 모델',
          model: { id: 'other' },
          model_fallback_ids: [mockModel.id],
        },
        {
          id: 'hidden',
          name: '설정 비공개',
          model: { id: mockModel.id },
          my_permissions: ['can_use'],
        },
        { id: 'other', name: '다른 모델', model: { id: 'other' } },
      ],
    })
    render(
      <ModelEditDialog
        model={{ ...mockModel, retires_on: '2099-01-01' }}
        open
        onOpenChange={vi.fn()}
      />,
    )
    expect(await screen.findByRole('link', { name: '주 모델' })).toHaveAttribute(
      'href',
      '/agents/first/settings',
    )
    expect(screen.getByRole('link', { name: '예비 모델' })).toHaveAttribute(
      'href',
      '/agents/second/settings',
    )
    expect(screen.queryByText('설정 비공개')).not.toBeInTheDocument()
    expect(screen.queryByText('다른 모델')).not.toBeInTheDocument()
  })

  it('keeps unknown capabilities unchanged, disallows negative cache rates and closes a stale editor', async () => {
    const original = {
      ...mockModel,
      version: '"before"',
      supports_function_calling: null,
      supports_vision: null,
      supports_reasoning: null,
      retires_on: '2100-10-10',
    }
    const onOpenChange = vi.fn()
    hooks.update.mockRejectedValueOnce(new ApiError(409, 'stale_version', 'Changed'))
    render(
      <ModelEditDialog
        model={original}
        models={[
          original,
          {
            ...mockModel,
            id: 'retired',
            display_name: '먼저 종료되는 모델',
            retires_on: '2100-10-09',
          },
          { ...mockModel, id: 'vectors', display_name: '벡터 모델', kind: 'embedding' },
        ]}
        open
        onOpenChange={onOpenChange}
      />,
    )
    const replacement = screen.getByLabelText('대체 모델')
    expect(within(replacement).queryByText(/먼저 종료되는 모델|벡터 모델/)).not.toBeInTheDocument()
    const read = screen.getByLabelText(/캐시 읽기/)
    const save = screen.getByRole('button', { name: '변경사항 저장' })
    await userEvent.type(read, '-1')
    expect(save).toBeDisabled()
    await userEvent.clear(read)
    await userEvent.type(read, '0.001')
    expect(save).toBeDisabled()
    await userEvent.clear(read)
    await userEvent.click(save)
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    expect(hooks.update).toHaveBeenCalledWith({
      id: original.id,
      version: original.version,
      data: expect.objectContaining({
        supports_function_calling: null,
        supports_vision: null,
        supports_reasoning: null,
        cost_per_cache_read_token: null,
      }),
    })
  })

  it('requires dimensions for a custom embedding model and sends kind with them', async () => {
    render(<ModelAddDialog open onOpenChange={vi.fn()} />)
    await chooseKind('임베딩 모델')
    await userEvent.click(screen.getByRole('tab', { name: '사용자 지정 ID' }))
    await userEvent.type(screen.getByLabelText(/모델 ID/), 'text-embedding-3-large')

    const dimensions = screen.getByLabelText(/차원/)
    expect(dimensions).toHaveValue(1024)
    hooks.test.mockResolvedValue({ success: true, response: 'vector of 1024 dimensions' })
    await userEvent.click(screen.getByTestId('custom-test-button'))
    await waitFor(() =>
      expect(hooks.test).toHaveBeenCalledWith({
        mode: 'preview',
        payload: expect.objectContaining({
          model_name: 'text-embedding-3-large',
          kind: 'embedding',
          embedding_dimensions: 1024,
        }),
      }),
    )

    const save = screen.getByRole('button', { name: '모델 저장' })
    await userEvent.clear(dimensions)
    expect(save).toBeDisabled()
    expect(screen.getByText('1~4096 사이의 정수를 넣으세요.')).toBeInTheDocument()
    await userEvent.type(dimensions, '5000')
    expect(save).toBeDisabled()
    await userEvent.clear(dimensions)
    await userEvent.type(dimensions, '3072')
    await userEvent.click(save)

    await waitFor(() =>
      expect(hooks.create).toHaveBeenCalledWith(
        expect.objectContaining({
          model_name: 'text-embedding-3-large',
          kind: 'embedding',
          embedding_dimensions: 3072,
        }),
      ),
    )
  })

  it('creates a chat model with no dimensions by default', async () => {
    render(<ModelAddDialog open onOpenChange={vi.fn()} />)
    await userEvent.click(screen.getByRole('tab', { name: '사용자 지정 ID' }))
    expect(screen.queryByLabelText(/차원/)).not.toBeInTheDocument()
    await userEvent.type(screen.getByLabelText(/모델 ID/), 'gpt-5')
    await userEvent.click(screen.getByRole('button', { name: '모델 저장' }))
    await waitFor(() =>
      expect(hooks.create).toHaveBeenCalledWith(
        expect.objectContaining({
          kind: 'chat',
          embedding_dimensions: null,
          default_credential_id: null,
        }),
      ),
    )
  })

  it('discovers with the selected kind and registers picks as that kind', async () => {
    hooks.discover.mockResolvedValue([
      {
        model_name: 'text-embedding-3-small',
        display_name: 'Embedding Small',
        source: 'litellm',
        provider: 'openai',
        context_window: null,
        max_output_tokens: null,
        cost_per_input_token: null,
        cost_per_output_token: null,
        input_modalities: null,
        output_modalities: null,
        supports_vision: null,
        supports_function_calling: null,
        supports_reasoning: null,
        already_registered: false,
        rankings: null,
      },
    ])
    render(<ModelAddDialog open onOpenChange={vi.fn()} />)
    await chooseKind('임베딩 모델')
    await userEvent.click(screen.getByRole('combobox', { name: 'LLM 자격증명' }))
    await userEvent.click(await screen.findByRole('option', { name: /OpenAI 키/ }))
    await userEvent.click(screen.getByRole('button', { name: '탐색' }))

    await waitFor(() =>
      expect(hooks.discover).toHaveBeenCalledWith({ credentialId: 'cred-1', kind: 'embedding' }),
    )
    const list = await screen.findByRole('list')
    await userEvent.click(within(list).getByRole('checkbox'))
    expect(within(list).getByRole('button', { name: /테스트/ })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '선택 항목 저장' }))
    await waitFor(() =>
      expect(hooks.create).toHaveBeenCalledWith(
        expect.objectContaining({
          model_name: 'text-embedding-3-small',
          kind: 'embedding',
          embedding_dimensions: 1024,
        }),
      ),
    )
  })

  it('explains what happens to an empty input limit, which only a chat model gets', async () => {
    render(<ModelEditDialog model={mockModel} open onOpenChange={vi.fn()} />)
    const limit = screen.getByLabelText('컨텍스트 윈도우')
    expect(limit).toHaveAccessibleDescription('비워 두면 알려진 값으로 채웁니다.')
    await userEvent.click(screen.getByTestId('e-kind-trigger'))
    await userEvent.click(await screen.findByRole('option', { name: '임베딩 모델' }))
    expect(limit).not.toHaveAccessibleDescription()
  })

  it('disables the default toggle for an embedding model and saves it as not default', async () => {
    render(
      <ModelEditDialog model={{ ...mockModel, is_default: true }} open onOpenChange={vi.fn()} />,
    )
    const defaultToggle = screen.getByRole('checkbox', { name: /기본/ })
    expect(defaultToggle).toBeChecked()
    expect(defaultToggle).not.toHaveAttribute('aria-disabled', 'true')

    await userEvent.click(screen.getByTestId('e-kind-trigger'))
    await userEvent.click(await screen.findByRole('option', { name: '임베딩 모델' }))
    expect(screen.getByRole('checkbox', { name: /기본/ })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: /기본/ })).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByText('임베딩 모델은 기본 모델로 정할 수 없습니다.')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: '변경사항 저장' }))
    await waitFor(() =>
      expect(hooks.update).toHaveBeenCalledWith({
        id: mockModel.id,
        data: expect.objectContaining({
          kind: 'embedding',
          embedding_dimensions: 1024,
          is_default: false,
        }),
      }),
    )
  })
})

it('keeps image-only registrations out of chat and preserves mixed and older models', () => {
  expect(hasChatOutput({ output_modalities: ['image'] })).toBe(false)
  expect(hasChatOutput({ output_modalities: ['text', 'image'] })).toBe(true)
  expect(hasChatOutput({ output_modalities: null })).toBe(true)
})

it('never borrows an unrelated key or guesses a compatible endpoint for a model test', () => {
  const keys = [
    { ...mockCredential, id: 'photo', definition_key: 'openai_compatible' },
    { ...mockCredential, id: 'google', definition_key: 'google_genai' },
  ]
  const resolve = (provider: string, id: string | null = null) =>
    resolveCredentialForModel({ provider, default_credential_id: id }, keys)
  expect(resolve('openai')).toBeUndefined()
  expect(resolve('google')).toBe('google')
  expect(resolve('google', 'photo')).toBeUndefined()
  expect(resolve('openai_compatible')).toBeUndefined()
  expect(resolve('openai_compatible', 'photo')).toBe('photo')
})
