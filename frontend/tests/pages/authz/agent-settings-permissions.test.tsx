import userEvent from '@testing-library/user-event'

import { render, screen, waitFor, within } from '../../test-utils'
import AgentSettingsPage from '@/app/agents/[agentId]/settings/page'
import { AgentSettingsGate } from '@/components/agent/agent-settings-gate'
import { agentsApi } from '@/lib/api/agents'
import { ApiError } from '@/lib/api/errors'
import { mockAgent } from '../../mocks/fixtures'

vi.mock('next/link', () => ({
  default: ({ children, href }: { children: React.ReactNode; href: string }) => (
    <a href={href}>{children}</a>
  ),
}))
vi.mock('sonner', () => ({ toast: mockToast }))
vi.mock('react', async () => {
  const actual = await vi.importActual('react')
  return {
    ...actual,
    use: (value: unknown) => {
      if (value && typeof value === 'object' && 'agentId' in value) return value
      return (actual as Record<string, unknown>).use(value)
    },
  }
})

const { mockUpdateAgent, mockToast } = vi.hoisted(() => ({
  mockUpdateAgent: vi.fn(),
  mockToast: { success: vi.fn(), error: vi.fn() },
}))
const mockUseAgent = vi.fn()
vi.mock('@/lib/hooks/use-agents', () => ({
  useAgents: () => ({ data: [], isLoading: false }),
  useAgent: (...args: unknown[]) => mockUseAgent(...args),
  usePromptEstimate: () => ({ isPending: false, mutate: vi.fn() }),
  useToolManifestPreview: () => ({ isPending: true }),
  useUpdateAgent: () => ({ mutateAsync: mockUpdateAgent, isPending: false }),
  useDeleteAgent: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useAgentAppearance: () => ({ data: undefined, isFetching: false, refetch: vi.fn() }),
  useSaveAgentAppearance: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSaveAgentAvatar: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))
const mockModels = vi.fn(() => ({ data: [] as unknown[] }))
vi.mock('@/lib/hooks/use-models', () => ({ useModels: () => mockModels() }))
vi.mock('@/lib/hooks/use-credentials', async (original) => ({
  ...(await original<typeof import('@/lib/hooks/use-credentials')>()),
  useCredentials: () => ({
    data: [{ id: 'cred-1', name: '내 OpenAI 키', definition_key: 'openai' }],
  }),
}))
vi.mock('@/lib/hooks/use-tools', () => ({ useTools: () => ({ data: [] }) }))
vi.mock('@/lib/hooks/use-skills', () => ({ useSkills: () => ({ data: [] }) }))
const mockApproval = vi.fn(() => ({ data: undefined, isError: false }) as unknown)
vi.mock('@/lib/hooks/use-tool-approval', () => ({ useToolApproval: () => mockApproval() }))
const mockGuardrails = vi.fn(() => ({ data: undefined, isLoading: true }) as unknown)
vi.mock('@/lib/hooks/use-guardrails', () => ({
  useAgentGuardrails: () => mockGuardrails(),
  useUpdateAgentGuardrails: () => ({ mutate: vi.fn(), isPending: false }),
}))
vi.mock('@/lib/hooks/use-middlewares', () => ({ useMiddlewares: () => ({ data: [] }) }))
vi.mock('@/lib/hooks/use-mcp-servers', () => ({
  useAllMcpTools: () => ({ data: [], isLoading: false }),
}))
vi.mock('@/app/agents/[agentId]/settings/_components/right-panel/agent-memo-section', () => ({
  AgentMemoSection: () => null,
}))
vi.mock('@/lib/hooks/use-memory', () => ({
  useAgentMemorySettings: () => ({ data: undefined, isLoading: false }),
  useUpdateAgentMemorySettings: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))
vi.mock('@/lib/hooks/use-triggers', () => ({
  useTriggers: () => ({ data: [] }),
  useCreateTrigger: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useUpdateTrigger: () => ({ mutate: vi.fn() }),
  useDeleteTrigger: () => ({ mutate: vi.fn(), isPending: false }),
}))
vi.mock('@/components/model/model-select', () => ({
  ModelSelect: ({ onValueChange }: { onValueChange: (id: string) => void }) => (
    <>
      <button onClick={() => onValueChange('same')}>같은 주소 모델</button>
      <button onClick={() => onValueChange('other')}>다른 제공자 모델</button>
      <button onClick={() => onValueChange('gateway')}>다른 주소 모델</button>
      <button onClick={() => onValueChange('own-key')}>기본 키가 다른 모델</button>
    </>
  ),
}))
vi.mock('@/components/agent/assistant-panel', () => ({
  AssistantPanel: () => <div data-testid="assistant-panel" />,
}))
vi.mock('@/components/ui/slider', () => ({ Slider: () => <div /> }))
vi.mock('@/components/sharing/resource-share-button', () => ({
  ResourceShareButton: () => <button type="button">에이전트 공유</button>,
}))

const ALL = [
  'can_run',
  'can_view_config',
  'can_clone',
  'can_edit',
  'can_share',
  'can_deploy',
  'can_delete',
]
const EDITOR = ['can_run', 'can_view_config', 'can_clone', 'can_edit']
const VIEWER = ['can_run', 'can_view_config', 'can_clone']

const agent = {
  ...mockAgent,
  runtime_name: 'test_agent',
  identity_mode: 'per_user',
  mcp_tools: [],
  skills: [],
  sub_agents: [],
  is_favorite: false,
  model_params: null,
  middleware_configs: [],
}

function renderAs(data: unknown, error: unknown = null) {
  mockUseAgent.mockReturnValue({
    data,
    isLoading: false,
    isError: !!error,
    error,
    refetch: vi.fn(),
  })
  return render(
    <AgentSettingsGate agentId="agent-1">
      <AgentSettingsPage
        params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
      />
    </AgentSettingsGate>,
  )
}

function expectEditor({ share, deploy }: { share: boolean; deploy: boolean }) {
  expect(screen.getByRole('button', { name: '저장' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '저장 전 지침 비교' })).toBeEnabled()
  expect(screen.getByRole('tab', { name: /대화로 수정하기/ })).toBeInTheDocument()
  expect(screen.getByTestId('agent-settings-form')).not.toBeDisabled()
  expect(screen.getByDisplayValue('Test Agent')).not.toHaveAttribute('readonly')
  expect(!!screen.queryByRole('button', { name: '에이전트 공유' })).toBe(share)
  expect(!!screen.queryByRole('tab', { name: /API/ })).toBe(deploy)
  expect(screen.getByRole('tab', { name: /테스트/ })).toBeInTheDocument()
  const form = screen.getByTestId('agent-settings-form')
  expect(within(form).getAllByRole('button', { name: '추가' })).toHaveLength(2)
  expect(screen.getByRole('button', { name: '모델 설정' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '하위 에이전트 관리' })).toBeInTheDocument()
}

describe('agent settings per permission level (plan 13.9)', () => {
  it('owner, legacy body without my_permissions: everything', () => {
    renderAs(agent)
    expectEditor({ share: true, deploy: true })
    expect(screen.getByLabelText('에이전트 더 보기')).toBeInTheDocument()
  })

  it('owner with every permission: everything', () => {
    renderAs({ ...agent, my_permissions: ALL })
    expectEditor({ share: true, deploy: true })
    expect(screen.getByLabelText('에이전트 더 보기')).toBeInTheDocument()
  })

  it('editor: edits, but no share, API panel or delete', () => {
    renderAs({ ...agent, my_permissions: EDITOR })
    expectEditor({ share: false, deploy: false })
    expect(screen.queryByLabelText('에이전트 더 보기')).not.toBeInTheDocument()
  })

  it('viewer: read-only screen', () => {
    renderAs({ ...agent, opener_questions: ['첫 질문'], my_permissions: VIEWER })
    expect(
      screen.getByText('보기 전용이에요. 수정하려면 편집 권한이 필요해요.'),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '저장' })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('에이전트 더 보기')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '에이전트 공유' })).not.toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: /대화로 수정하기/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: /API/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: /테스트/ })).not.toBeInTheDocument()
    expect(screen.getByRole('tab', { name: /시작 질문/ })).toHaveAttribute('aria-selected', 'true')
    const form = screen.getByTestId('agent-settings-form')
    const region = screen.getByRole('region', { name: '에이전트 설정' })
    expect(region).toContainElement(form)
    expect(region).toHaveAttribute('tabindex', '0')
    region.focus()
    expect(region).toHaveFocus()
    expect(within(form).queryByRole('button', { name: /추가/ })).not.toBeInTheDocument()
    expect(screen.getByText('첫 질문')).toBeInTheDocument()
    for (const name of ['추가', '편집', '삭제', '모델 설정', '하위 에이전트 관리']) {
      expect(screen.queryByRole('button', { name })).not.toBeInTheDocument()
    }
    expect(screen.getByTestId('agent-settings-form')).toBeDisabled()
    expect(screen.queryByRole('button', { name: '저장 전 지침 비교' })).not.toBeInTheDocument()
    expect(screen.getByDisplayValue('Test Agent')).toHaveAttribute('readonly')
  })

  it('runner: the whole route is the permission notice with a request button', () => {
    renderAs({ id: 'agent-1', view: 'runner', name: 'Test Agent', my_permissions: ['can_run'] })
    expect(screen.getByText('권한이 필요해요')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '권한 요청' })).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: /폼/ })).not.toBeInTheDocument()
  })

  it('none: a hidden agent is not found, a visible one offers a request', () => {
    const { unmount } = renderAs(undefined, new ApiError(404, 'AGENT_NOT_FOUND', 'x'))
    expect(screen.getByText('찾을 수 없어요')).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: /폼/ })).not.toBeInTheDocument()
    unmount()
    renderAs(undefined, new ApiError(403, 'permission_required', 'x', { request_access: true }))
    expect(screen.getByRole('button', { name: '권한 요청' })).toBeInTheDocument()
  })
})

const OWNER_ONLY = [
  'model_connection',
  'identity_mode',
  'tool_approval',
  'reference',
  'recursion_limit',
  'human_in_the_loop',
  'pii',
  'model_call_limit',
  'tool_call_limit',
  'guardrails',
]
const NOTE = '소유자만 바꿀 수 있어요.'
const shared = {
  ...agent,
  my_permissions: EDITOR,
  owner_only_settings: OWNER_ONLY,
  middleware_configs: [
    { type: 'pii', params: {} },
    { type: 'tool_retry', params: {} },
  ],
  runtime_policy: {
    version: 1,
    filesystem: { mode: 'inspect' },
    todo: { enabled: true },
    summarization: { mode: 'auto' },
    reference: { past_conversations: false },
  },
}

describe('someone else’s agent an editor opens', () => {
  beforeEach(() => {
    mockUpdateAgent.mockReset()
    mockToast.error.mockReset()
    mockToast.success.mockReset()
    mockModels.mockReturnValue({ data: [] })
    mockApproval.mockReturnValue({
      data: { revision: 0, source: 'stored', settings: null, tools: [], parts: [] },
      isError: false,
    })
    mockGuardrails.mockReturnValue({
      isLoading: false,
      data: {
        mode: 'inherit',
        template_ref: null,
        rule_overrides: {},
        policy_mode: 'default',
        policy_default_template: null,
        locked_rules: [],
        templates: [],
        effective: null,
        tool_risk: {
          read_only: 'allow',
          write_internal: 'approval',
          external_mutation: 'approval',
          code_execution: 'approval',
          unknown: 'approval',
        },
      },
    })
  })

  it('locks what only the owner changes and leaves the rest open', async () => {
    const user = userEvent.setup()
    renderAs(shared)
    const form = screen.getByTestId('agent-settings-form')
    expect(within(form).queryByRole('button', { name: '제거 pii' })).not.toBeInTheDocument()
    expect(within(form).getByText(NOTE)).toBeInTheDocument()
    expect(within(form).getByRole('button', { name: '제거 tool_retry' })).toBeEnabled()

    await user.click(screen.getByRole('tab', { name: '설정' }))
    expect(screen.getByRole('button', { name: /에이전트 고정/ })).toBeDisabled()
    expect(screen.getByRole('combobox', { name: '예약' })).toBeDisabled()
    expect(screen.getByRole('switch', { name: '과거 대화 참조 연결' })).toHaveAttribute(
      'aria-disabled',
      'true',
    )
    expect(screen.getByRole('button', { name: '권장 설정 사용' })).toBeDisabled()
    const guardrails = screen.getByTestId('agent-guardrail-card')
    expect(within(guardrails).getByText(NOTE)).toBeInTheDocument()
    for (const button of within(guardrails).getAllByRole('button')) expect(button).toBeDisabled()
  })

  function modelRows() {
    const row = { provider: 'openai', base_url: null, display_name: 'm', is_visible: true }
    mockModels.mockReturnValue({
      data: [
        { ...row, id: agent.model.id, default_credential_id: null },
        { ...row, id: 'same', default_credential_id: null },
        { ...row, id: 'own-key', default_credential_id: 'cred-other' },
        { ...row, id: 'other', provider: 'anthropic', default_credential_id: null },
        {
          ...row,
          id: 'gateway',
          base_url: 'https://gateway.example.com/v1',
          default_credential_id: null,
        },
      ],
    })
  }

  it.each([
    [true, /소유자가 연결한 openai 키로 쓸 수 없어 저장되지 않아요/],
    [false, /지금과 다른 키가 쓰일 수 있어 저장되지 않아요/],
  ])('tells an editor before saving (owner connected a key: %s)', async (connected, refused) => {
    const user = userEvent.setup()
    modelRows()
    vi.spyOn(agentsApi, 'ownerOnlyModels').mockResolvedValue({
      model_ids: ['other', 'gateway', ...(connected ? [] : ['own-key'])],
      fallback_ids: [],
    })
    renderAs({ ...shared, owner_model_connected: connected })
    await user.click(screen.getByRole('button', { name: '모델 설정' }))
    expect(screen.queryByText(refused)).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '다른 제공자 모델' }))
    expect(await screen.findByText(refused)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '같은 주소 모델' }))
    expect(screen.queryByText(refused)).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '다른 주소 모델' }))
    expect(screen.getByText(refused)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '기본 키가 다른 모델' }))
    expect(screen.queryByText(refused) !== null).toBe(!connected)
    expect(screen.queryByRole('button', { name: '모델과 키 고르기' })).not.toBeInTheDocument()
  })

  const mine = {
    ...shared,
    my_permissions: ALL,
    owner_only_settings: [],
    owner_model_connected: false,
    can_manage_model_connection: true,
    llm_credential_id: 'cred-1',
  }

  it('lets the owner choose the model and a key that fits it together', async () => {
    const user = userEvent.setup()
    modelRows()
    renderAs(mine)
    await user.click(screen.getByRole('button', { name: '모델 설정' }))
    expect(screen.queryByText(/이 모델에 쓸 수 없어/)).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '다른 제공자 모델' }))
    expect(screen.getByText(/이 모델에 쓸 수 없어 이대로는 저장되지 않아요/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '모델과 키 고르기' }))
    const dialog = await screen.findByRole('dialog', { name: '대화 모델 연결' })
    expect(within(dialog).getByRole('alert')).toHaveTextContent('내 OpenAI 키')
    mockUpdateAgent.mockResolvedValue({ ...mine, model: { ...agent.model, id: 'other' } })
    await user.click(within(dialog).getByRole('button', { name: '에이전트에 저장' }))
    expect(mockUpdateAgent).toHaveBeenCalledWith({ model_id: 'other', llm_credential_id: null })
  })

  it('keeps what the owner chose there when the page is saved next', async () => {
    const user = userEvent.setup()
    modelRows()
    renderAs({ ...mine, model_params: { reasoning_effort: 'high' } })
    await user.click(screen.getByRole('button', { name: '모델 설정' }))
    await user.click(screen.getByRole('button', { name: '다른 제공자 모델' }))
    await user.click(screen.getByRole('button', { name: '모델과 키 고르기' }))
    const dialog = await screen.findByRole('dialog', { name: '대화 모델 연결' })
    mockUpdateAgent.mockResolvedValue({
      ...mine,
      model_params: { reasoning_effort: 'high' },
      model: { ...agent.model, id: 'gateway' },
      llm_credential_id: null,
      updated_at: '2030-01-01T00:00:00',
    })
    await user.click(within(dialog).getByRole('button', { name: '에이전트에 저장' }))
    await waitFor(() => expect(dialog).not.toBeInTheDocument())
    await user.click(screen.getByRole('button', { name: '완료' }))
    await user.type(await screen.findByDisplayValue('Test Agent'), '!')
    await user.click(screen.getByRole('button', { name: '저장' }))
    await waitFor(() => expect(mockUpdateAgent).toHaveBeenCalledTimes(2))
    expect(mockUpdateAgent.mock.lastCall?.[0]).toMatchObject({
      model_id: 'gateway',
      model_params: { reasoning_effort: 'high' },
    })
  })

  it('offers the owner both when the current model is no longer listed', async () => {
    const user = userEvent.setup()
    modelRows()
    renderAs({ ...mine, model: { ...agent.model, id: 'retired' } })
    await user.click(screen.getByRole('button', { name: '모델 설정' }))
    await user.click(screen.getByRole('button', { name: '다른 주소 모델' }))
    expect(screen.getByText(/지금 모델이 목록에 없어서/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '모델과 키 고르기' })).toBeInTheDocument()
  })

  it('shows the owner of an agent saved with the wrong key what to fix', () => {
    modelRows()
    renderAs({ ...mine, model: { ...agent.model, id: 'other' } })
    expect(screen.getByText(/다른 제공자의 키라서 쓰이지 않아요/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '모델과 키 고르기' })).toBeInTheDocument()
  })

  it('says how to fix a save refused for the model and its key', async () => {
    const user = userEvent.setup()
    mockUpdateAgent.mockRejectedValue(new ApiError(422, 'model_key_mismatch', 'x'))
    renderAs(mine)
    await user.type(screen.getAllByRole('textbox')[0], '1')
    await user.click(screen.getByRole('button', { name: '저장' }))
    await waitFor(() =>
      expect(mockToast.error).toHaveBeenCalledWith(
        '연결한 키를 이 모델에는 쓸 수 없어 저장하지 않았어요.',
        expect.objectContaining({ description: '모델 설정에서 모델과 키를 함께 골라 주세요.' }),
      ),
    )
  })

  it('leaves everything open for the owner', async () => {
    const user = userEvent.setup()
    renderAs({ ...shared, my_permissions: ALL, owner_only_settings: [] })
    await user.click(screen.getByRole('tab', { name: '설정' }))
    expect(screen.getByRole('button', { name: /에이전트 고정/ })).toBeEnabled()
    expect(screen.getByRole('button', { name: '제거 pii' })).toBeEnabled()
    expect(screen.queryByText(NOTE)).not.toBeInTheDocument()
  })

  it('names what to ask the owner for when a save is refused', async () => {
    const user = userEvent.setup()
    mockUpdateAgent.mockRejectedValue(
      new ApiError(403, 'owner_only_settings', 'x', { settings: ['pii', 'identity_mode'] }),
    )
    renderAs(shared)
    await user.type(screen.getByDisplayValue('Test Agent'), '!')
    await user.click(screen.getByRole('button', { name: '저장' }))
    await waitFor(() =>
      expect(mockToast.error).toHaveBeenCalledWith(
        '소유자만 바꿀 수 있는 설정이 있어 저장하지 않았어요.',
        expect.objectContaining({
          description: '개인정보 보호, 자격증명 사용 방식 설정은 소유자에게 부탁해 주세요.',
        }),
      ),
    )
  })

  it('shows linked tools that are missing from my own list, and which were shared', async () => {
    renderAs({
      ...shared,
      tools: [
        { id: 'tool-theirs', name: '소유자 도구' },
        { id: 'tool-shared', name: '빌린 도구' },
      ],
      shared_link_ids: ['tool-shared'],
      hidden_links: { tool: 1, skill: 1 },
    })
    const form = screen.getByTestId('agent-settings-form')
    expect(within(form).getByRole('button', { name: '제거 소유자 도구' })).toBeEnabled()
    expect(within(form).getByRole('button', { name: '제거 빌린 도구' })).toBeEnabled()
    expect(within(form).getAllByText('공유받음')).toHaveLength(1)
    expect(
      within(form).getByText('내가 볼 수 없는 연결 2개가 더 있어요. 저장해도 그대로 있어요.'),
    ).toBeInTheDocument()
    expect(within(form).queryByRole('button', { name: '모두 떼기' })).not.toBeInTheDocument()
  })

  it('sends the connections it showed with the save', async () => {
    const user = userEvent.setup()
    mockUpdateAgent.mockResolvedValue(shared)
    renderAs(shared)
    await user.type(screen.getByDisplayValue('Test Agent'), '!')
    await user.click(screen.getByRole('button', { name: '저장' }))
    await waitFor(() =>
      expect(mockUpdateAgent).toHaveBeenCalledWith(
        expect.objectContaining({
          shown_link_ids: [
            ...shared.tools,
            ...(shared.mcp_tools ?? []),
            ...(shared.skills ?? []),
            ...(shared.sub_agents ?? []),
          ].map((row) => row.id),
        }),
      ),
    )
  })

  it('lets the owner remove the connections they cannot see after confirming', async () => {
    const user = userEvent.setup()
    mockUpdateAgent.mockResolvedValue(agent)
    renderAs({
      ...agent,
      my_permissions: ALL,
      owner_only_settings: [],
      hidden_links: { agent: 1 },
    })
    await user.click(screen.getByRole('button', { name: '모두 떼기' }))
    expect(mockUpdateAgent).not.toHaveBeenCalled()
    const dialog = await screen.findByRole('alertdialog')
    await user.click(within(dialog).getByRole('button', { name: '떼기' }))
    expect(mockUpdateAgent).toHaveBeenCalledWith({ remove_hidden_links: true })
    await waitFor(() => expect(mockToast.success).toHaveBeenCalled())
  })
})
