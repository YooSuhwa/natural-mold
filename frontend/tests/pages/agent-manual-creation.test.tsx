import { http, HttpResponse } from 'msw'
import { mockModelList } from '../mocks/fixtures'
import { server } from '../setup'
import { render, screen, userEvent, within } from '../test-utils'
import ManualCreationPage from '@/app/agents/new/manual/page'
import ko from '../../messages/ko.json'

const mockUseModels = vi.fn()
const mockRefetchModels = vi.fn()

vi.mock('next/navigation', () => ({
  useRouter: () => ({ back: vi.fn(), replace: vi.fn() }),
}))

vi.mock('@xyflow/react', async (importOriginal) =>
  (await import('../mocks/react-flow')).reactFlowWithOnly('agent', importOriginal),
)

vi.mock('@/components/agent/assistant-panel', () => ({ AssistantPanel: () => null }))

vi.mock('@/lib/hooks/use-models', () => ({
  useModels: () => mockUseModels(),
}))

vi.mock('@/lib/hooks/use-agents', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/hooks/use-agents')>()),
  useCreateAgent: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))

vi.mock('@/lib/hooks/use-tools', () => ({
  useTools: () => ({ data: [] }),
}))

vi.mock('@/lib/hooks/use-skills', () => ({
  useSkills: () => ({ data: [] }),
}))

vi.mock('@/lib/hooks/use-middlewares', () => ({
  useMiddlewares: () => ({ data: [] }),
}))

beforeAll(() => import('@/components/agent/visual-settings/visual-settings-island'), 30_000)

describe('ManualCreationPage model availability', () => {
  beforeEach(() => {
    mockRefetchModels.mockReset()
  })

  it.each([
    ['a terminal model-query error', { data: undefined, isLoading: false, isError: true }],
    ['an empty loaded model list', { data: [], isLoading: false, isError: false }],
  ])('renders a retryable error surface for %s', async (_scenario, queryState) => {
    const user = userEvent.setup()
    mockUseModels.mockReturnValue({ ...queryState, refetch: mockRefetchModels })

    render(<ManualCreationPage />)

    expect(screen.getByRole('heading', { name: '문제가 발생했습니다' })).toBeInTheDocument()
    expect(
      screen.getByText('모델 정보를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.'),
    ).toBeInTheDocument()
    expect(screen.queryByPlaceholderText('에이전트 이름')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '다시 시도' }))

    expect(mockRefetchModels).toHaveBeenCalledOnce()
  })
})

it('puts the settings typed in the visual tab into the form', async () => {
  const user = userEvent.setup()
  mockUseModels.mockReturnValue({ data: mockModelList, isLoading: false, isError: false })
  render(<ManualCreationPage />)
  await user.click(screen.getByRole('tab', { name: '비주얼' }))
  await user.click(await screen.findByRole('button', { name: '에이전트 편집' }))
  const editor = within(await screen.findByRole('dialog', { name: '이름' }))
  await user.type(editor.getByRole('textbox', { name: '이름' }), '새 이름')
  await user.type(editor.getByRole('textbox', { name: '설명' }), '새 설명')
  await user.type(editor.getByRole('textbox', { name: '시스템 프롬프트' }), '새 지침')

  await user.click(editor.getByRole('button', { name: '완료' }))

  expect(await screen.findByRole('textbox', { name: '이름' })).toHaveValue('새 이름')
  expect(screen.getByRole('textbox', { name: '설명' })).toHaveValue('새 설명')
  await user.click(screen.getByRole('tab', { name: '폼' }))
  expect(screen.getByPlaceholderText('에이전트 지침을 입력하세요')).toHaveValue('새 지침')
})

it('previews what is typed before the agent is saved', async () => {
  const user = userEvent.setup()
  const sent: unknown[] = []
  server.use(
    http.post('*/api/agents/prompt-preview', async ({ request }) => {
      sent.push(await request.json())
      return HttpResponse.json({
        version: null,
        estimated_tokens: 120,
        blocks: [{ origin: 'author', text: '보낼 지침' }],
        tools: [],
        warnings: [],
        excluded: [],
      })
    }),
  )
  mockUseModels.mockReturnValue({ data: mockModelList, isLoading: false, isError: false })
  render(<ManualCreationPage />)
  await user.type(screen.getByPlaceholderText('에이전트 지침을 입력하세요'), '새 지침')
  await user.click(screen.getByRole('button', { name: ko.agent.settings.draftPreview.title }))
  expect(await screen.findByText('보낼 지침')).toBeVisible()

  expect(sent).toMatchObject([
    {
      agent_id: null,
      draft: {
        system_prompt: '새 지침',
        model_id: mockModelList[0].id,
        identity_mode: 'per_user',
        tool_ids: [],
        middleware_configs: [],
      },
    },
  ])
})
