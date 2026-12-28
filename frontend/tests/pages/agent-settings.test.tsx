import { QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { toast } from 'sonner'
import { server } from '../setup'
import { createTestQueryClient, render, screen, userEvent, waitFor, within } from '../test-utils'
import AgentSettingsPage from '@/app/agents/[agentId]/settings/page'
import { SettingsPanel } from '@/app/agents/[agentId]/settings/_components/right-panel/settings-panel'
import { ApiError } from '@/lib/api/errors'
import { DelegationDeclinedError } from '@/lib/sharing/delegation-confirm-request'
import type { AgentReadiness } from '@/lib/types/readiness'
import { mockAgent, mockConversation, mockToolList } from '../mocks/fixtures'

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

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}))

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

const mockUseAgent = vi.fn()
const mockUseModels = vi.fn()
const mockRefetchAgent = vi.fn()

const mockUpdateAgent = vi.fn().mockResolvedValue({})
const mockDeleteAgent = vi.fn().mockResolvedValue({})
const mockUpdateAgentMemorySettings = vi.fn().mockResolvedValue({})

vi.mock('@/lib/hooks/use-agents', () => ({
  useAgents: () => ({ data: [], isLoading: false }),
  useAgent: (...args: unknown[]) => mockUseAgent(...args),
  useCreateAgent: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useUpdateAgent: () => ({ mutateAsync: mockUpdateAgent, isPending: false }),
  useDeleteAgent: () => ({ mutateAsync: mockDeleteAgent, isPending: false }),
  useToggleFavorite: () => ({ mutate: vi.fn() }),
  useAgentAppearance: () => ({ data: undefined, isFetching: false, refetch: vi.fn() }),
  useSaveAgentAppearance: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSaveAgentAvatar: () => ({ mutateAsync: vi.fn(), isPending: false }),
  usePromptEstimate: () => ({ isPending: false, mutate: vi.fn() }),
  useToolManifestPreview: () => ({ isPending: true }),
}))

vi.mock('@/lib/hooks/use-models', () => ({
  useModels: () => mockUseModels(),
}))

const mockUseTools = vi.fn()
const mockUseAllMcpTools = vi.fn()

vi.mock('@/lib/hooks/use-tools', () => ({
  useTools: () => mockUseTools(),
}))

vi.mock('@/lib/hooks/use-skills', () => ({
  useSkills: () => ({ data: [] }),
}))

vi.mock('@/lib/hooks/use-middlewares', () => ({
  useMiddlewares: () => ({ data: [] }),
}))

vi.mock('@/lib/hooks/use-mcp-servers', () => ({
  useAllMcpTools: () => mockUseAllMcpTools(),
}))

vi.mock('@/lib/hooks/use-memory', () => ({
  useAgentMemo: () => ({ isPending: true }),
  useAgentMemoProposals: () => ({ isPending: true }),
  useSetAgentMemoEnabled: () => ({ isPending: false }),
  useUpdateAgentMemoContent: () => ({ isPending: false }),
  useDecideAgentMemoProposal: () => ({ isPending: false }),
  useAgentMemorySettings: () => ({
    data: {
      memory_policy_override: 'inherit',
      memory_scopes_override: 'inherit',
      trigger_memory_policy_override: 'inherit',
    },
    isLoading: false,
  }),
  useUpdateAgentMemorySettings: () => ({
    mutateAsync: mockUpdateAgentMemorySettings,
    isPending: false,
  }),
}))

const mockCreateTrigger = vi.fn().mockResolvedValue({})
const mockUpdateTrigger = vi.fn()
const mockDeleteTrigger = vi.fn()

vi.mock('@/lib/hooks/use-triggers', () => ({
  useTriggers: (...args: unknown[]) => mockUseTriggers(...args),
  useCreateTrigger: () => ({ mutateAsync: mockCreateTrigger, isPending: false }),
  useUpdateTrigger: () => ({ mutate: mockUpdateTrigger }),
  useDeleteTrigger: () => ({ mutate: mockDeleteTrigger, isPending: false }),
}))

const mockUseTriggers = vi.fn()

vi.mock('@/components/model/model-select', () => ({
  ModelSelect: ({
    value,
    onValueChange,
  }: {
    value: string
    onValueChange: (v: string) => void
  }) => (
    <select
      data-testid="model-select"
      value={value}
      onChange={(e) => onValueChange(e.target.value)}
    >
      <option value="model-1">GPT-4o</option>
      <option value="model-2">Claude Sonnet 4</option>
    </select>
  ),
}))

vi.mock('@/components/agent/assistant-panel', () => ({
  AssistantPanel: () => <div data-testid="assistant-panel" />,
}))

vi.mock('@/components/chat/ag-ui-runtime-section', () => ({
  AgUiRuntimeSection: ({ conversationId }: { conversationId: string }) => (
    <textarea aria-label={`테스트 대화 ${conversationId}`} />
  ),
}))

vi.mock('@/components/chat/right-rail/chat-right-rail', () => ({ ChatRightRail: () => null }))

vi.mock('@/components/ui/alert-dialog', () => ({
  AlertDialog: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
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
    className?: string
  }) => <button onClick={onClick}>{children}</button>,
  AlertDialogCancel: ({ children }: { children: React.ReactNode }) => <button>{children}</button>,
  AlertDialogTrigger: ({ render }: { render: React.ReactNode }) => <>{render}</>,
}))

vi.mock('@/components/shared/delete-confirm-dialog', () => ({
  DeleteConfirmDialog: ({
    open,
    onConfirm,
    onOpenChange,
  }: {
    open: boolean
    onConfirm: () => void
    onOpenChange: (v: boolean) => void
    title?: string
    description?: string
    cancelLabel?: string
    confirmLabel?: string
    isPending?: boolean
  }) =>
    open ? (
      <div data-testid="delete-confirm-dialog">
        <button onClick={onConfirm}>확인 삭제</button>
        <button onClick={() => onOpenChange(false)}>취소</button>
      </div>
    ) : null,
}))

vi.mock('@/components/ui/slider', () => ({
  Slider: () => <div data-testid="slider" />,
}))

const fullAgent = {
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

describe('AgentSettingsPage', () => {
  beforeEach(() => {
    mockUpdateAgent.mockClear()
    mockRefetchAgent.mockClear()
    mockUseAgent.mockReturnValue({
      data: undefined,
      isLoading: false,
      isError: false,
      refetch: mockRefetchAgent,
    })
    mockUseModels.mockReturnValue({ data: [] })
    mockUseTools.mockReturnValue({ data: undefined })
    mockUseAllMcpTools.mockReturnValue({ data: [], isLoading: false })
    mockUseTriggers.mockReturnValue({ data: undefined })
  })

  it('shows loading skeleton when agent is loading', () => {
    mockUseAgent.mockReturnValue({ data: undefined, isLoading: true })
    const { container } = render(
      <AgentSettingsPage
        params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
      />,
    )
    const skeletons = container.querySelectorAll("[data-slot='skeleton']")
    expect(skeletons.length).toBeGreaterThan(0)
  })

  it('keeps the editor hidden behind one generic error surface and retries the agent query', async () => {
    mockUseAgent.mockReturnValue({
      data: undefined,
      isLoading: false,
      isError: true,
      refetch: mockRefetchAgent,
    })
    const user = userEvent.setup()

    render(
      <AgentSettingsPage
        params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
      />,
    )

    expect(screen.getByRole('alert')).toHaveTextContent('문제가 발생했습니다')
    expect(screen.getByRole('alert')).toHaveTextContent(
      '에이전트를 찾을 수 없거나 접근 권한이 없습니다.',
    )
    expect(screen.queryByRole('tab', { name: '폼' })).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '다시 시도' }))
    expect(mockRefetchAgent).toHaveBeenCalledOnce()
  })

  it('renders header with name + description inputs filled from agent data', () => {
    mockUseAgent.mockReturnValue({ data: fullAgent, isLoading: false })
    mockUseTools.mockReturnValue({ data: mockToolList })
    mockUseTriggers.mockReturnValue({ data: [] })
    render(
      <AgentSettingsPage
        params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
      />,
    )
    expect(screen.getByDisplayValue('Test Agent')).toBeInTheDocument()
    expect(screen.getByDisplayValue('A test agent')).toBeInTheDocument()
  })

  it('offers the run-time tool information only while the server attaches it', () => {
    const notice =
      '이제 도구 목록은 실행할 때 자동으로 붙어요. 지침에 적어 둔 도구 목록은 지워도 돼요.'
    const saved = '## Role\n돕는다.\n\n## Tool Guidelines\n### web_search\n- Purpose: 검색'
    mockUseTools.mockReturnValue({ data: mockToolList })
    mockUseTriggers.mockReturnValue({ data: [] })
    mockUseAgent.mockReturnValue({
      data: { ...fullAgent, system_prompt: saved, tool_manifest_prompt_active: false },
      isLoading: false,
    })
    const params = { agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>
    const { unmount } = render(<AgentSettingsPage params={params} />)

    expect(screen.queryByText(notice)).not.toBeInTheDocument()
    expect(screen.queryByTestId('tool-manifest-preview')).not.toBeInTheDocument()
    unmount()

    mockUseAgent.mockReturnValue({
      data: { ...fullAgent, system_prompt: saved, tool_manifest_prompt_active: true },
      isLoading: false,
    })
    render(<AgentSettingsPage params={params} />)

    expect(screen.getByText(notice)).toBeInTheDocument()
    expect(screen.getByTestId('tool-manifest-preview')).toBeInTheDocument()
  })

  it('renders form / visual tabs', () => {
    mockUseAgent.mockReturnValue({ data: fullAgent, isLoading: false })
    mockUseTools.mockReturnValue({ data: mockToolList })
    mockUseTriggers.mockReturnValue({ data: [] })
    render(
      <AgentSettingsPage
        params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
      />,
    )
    expect(screen.getByRole('tab', { name: /폼/ })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: /비주얼/ })).toBeInTheDocument()
  })

  it('reveals deletion only in the more menu', async () => {
    mockUseAgent.mockReturnValue({ data: fullAgent, isLoading: false })
    mockUseTools.mockReturnValue({ data: mockToolList })
    mockUseTriggers.mockReturnValue({ data: [] })
    render(
      <AgentSettingsPage
        params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
      />,
    )
    expect(screen.getByLabelText('돌아가기')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '에이전트 삭제' })).not.toBeInTheDocument()
    await userEvent.setup().click(screen.getByRole('button', { name: '에이전트 더 보기' }))
    expect(await screen.findByRole('menuitem', { name: '에이전트 삭제' })).toBeVisible()
    await userEvent.keyboard('{Escape}')
    expect(
      within(screen.getByRole('banner')).getByRole('button', { name: '저장' }),
    ).toBeInTheDocument()
  })

  it('right pane mounts the AssistantPanel', () => {
    mockUseAgent.mockReturnValue({ data: fullAgent, isLoading: false })
    mockUseTools.mockReturnValue({ data: mockToolList })
    mockUseTriggers.mockReturnValue({ data: [] })
    render(
      <AgentSettingsPage
        params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
      />,
    )
    expect(screen.getByTestId('assistant-panel')).toBeInTheDocument()
  })

  it('keeps the test conversation through a new profile image and starts another one with each save', async () => {
    let approval = {
      revision: 0,
      source: 'legacy_compat',
      settings: {},
      company_actions: {},
      company_always_ask: [],
      tools: [],
    }
    server.use(
      http.get('*/api/agents/agent-1/tool-approval', () => HttpResponse.json(approval)),
      http.patch('*/api/agents/agent-1/tool-approval', () => {
        approval = { ...approval, revision: 1, settings: { paths: { trigger: 'auto' } } }
        return HttpResponse.json(approval)
      }),
      http.post('*/api/agents/agent-1/conversations/settings-test', async ({ request }) => {
        const { request_id: id } = (await request.json()) as { request_id: string }
        return HttpResponse.json({ ...mockConversation, id }, { status: 201 })
      }),
    )
    const user = userEvent.setup()
    const params = { agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>
    const open = async () => {
      const client = createTestQueryClient()
      const page = () => (
        <QueryClientProvider client={client}>
          <AgentSettingsPage params={params} />
        </QueryClientProvider>
      )
      const { rerender, unmount } = render(page())
      await user.click(screen.getByRole('tab', { name: '테스트' }))
      const refetch = (change: object) => {
        mockUseAgent.mockReturnValue({ data: { ...fullAgent, ...change }, isLoading: false })
        rerender(page())
      }
      return { refetch, unmount }
    }
    const conversation = () => screen.findByRole('textbox', { name: /^테스트 대화 / })
    mockUseAgent.mockReturnValue({ data: fullAgent, isLoading: false })

    const { refetch, unmount } = await open()
    const first = await conversation()
    await user.type(first, '쓰던 글')

    refetch({
      updated_at: '2026-01-01T00:00:01Z',
      image_url: '/api/agents/agent-1/image?t=1',
      image_source: '3d',
      image_appearance_version: 0,
      image_capture_version: 1,
    })
    expect(await conversation()).toBe(first)
    expect(first).toHaveValue('쓰던 글')

    refetch({ updated_at: '2026-01-01T00:00:02Z', system_prompt: '바꾼 지침' })
    const second = await conversation()
    expect(second).toHaveValue('')
    expect(second).not.toHaveAccessibleName(first.getAttribute('aria-label') ?? '')

    refetch({ updated_at: '2026-01-01T00:00:03Z' })
    const third = (await conversation()).getAttribute('aria-label')
    expect(third).not.toBe(first.getAttribute('aria-label'))
    expect(third).not.toBe(second.getAttribute('aria-label'))

    await user.click(screen.getByRole('tab', { name: '설정' }))
    await user.selectOptions(await screen.findByLabelText('예약'), 'auto')
    await user.click(screen.getByRole('button', { name: '승인 설정 저장' }))
    await screen.findByText('승인 설정을 저장했습니다.')
    await user.click(screen.getByRole('tab', { name: '테스트' }))
    const fourth = (await conversation()).getAttribute('aria-label')
    expect(fourth).not.toBe(third)

    unmount()
    await open()
    expect(await conversation()).toHaveAccessibleName(fourth ?? '')
  })

  it('returns to the same test conversation after the approval settings could not be read once', async () => {
    let readable = true
    server.use(
      http.get('*/api/agents/agent-1/tool-approval', () =>
        readable
          ? HttpResponse.json({
              revision: 0,
              source: 'legacy_compat',
              settings: {},
              company_actions: {},
              company_always_ask: [],
              tools: [],
            })
          : new HttpResponse(null, { status: 500 }),
      ),
      http.post('*/api/agents/agent-1/conversations/settings-test', async ({ request }) => {
        const { request_id: id } = (await request.json()) as { request_id: string }
        return HttpResponse.json({ ...mockConversation, id }, { status: 201 })
      }),
    )
    mockUseAgent.mockReturnValue({ data: fullAgent, isLoading: false })
    const user = userEvent.setup()
    const open = async () => {
      const { unmount } = render(
        <AgentSettingsPage
          params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
        />,
      )
      await user.click(screen.getByRole('tab', { name: '테스트' }))
      return unmount
    }
    const conversation = () => screen.findByRole('textbox', { name: /^테스트 대화 / })
    const close = await open()
    const saved = (await conversation()).getAttribute('aria-label')
    close()

    readable = false
    await open()
    expect(await screen.findByText('테스트 대화를 열 수 없어요.')).toBeInTheDocument()
    readable = true
    await user.click(screen.getByRole('button', { name: '다시 시도' }))

    expect(await conversation()).toHaveAccessibleName(saved ?? '')
  })

  it('settings panel exposes memory override settings', () => {
    render(
      <SettingsPanel
        agentId="agent-1"
        imageUrl={null}
        name="Test Agent"
        identityMode="per_user"
        onIdentityModeChange={vi.fn()}
        runtimePolicy={null}
        onRuntimePolicyChange={vi.fn()}
        modelContextWindow={null}
      />,
    )

    expect(screen.getByText('메모리 정책')).toBeInTheDocument()
    expect(screen.getAllByText('전역 정책 상속')).toHaveLength(2)
  })

  it('calls updateAgent when save is clicked after editing name', async () => {
    mockUseAgent.mockReturnValue({ data: fullAgent, isLoading: false })
    mockUseTools.mockReturnValue({ data: mockToolList })
    mockUseTriggers.mockReturnValue({ data: [] })
    const user = userEvent.setup()
    render(
      <AgentSettingsPage
        params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
      />,
    )
    const nameInput = screen.getByDisplayValue('Test Agent')
    await user.clear(nameInput)
    await user.type(nameInput, 'Updated Agent')
    await user.click(within(screen.getByRole('banner')).getByRole('button', { name: '저장' }))
    expect(mockUpdateAgent).toHaveBeenCalledWith(expect.objectContaining({ name: 'Updated Agent' }))
  })

  it.each([
    {
      case: 'stays quiet when the user cancels the account confirmation',
      error: new DelegationDeclinedError(),
      shown: [],
    },
    {
      case: 'names the personal accounts that kept a shared agent from being saved',
      error: new ApiError(409, 'personal_account_shared', 'no', {
        personal_accounts: [
          { resource_type: 'tool', name: '내 메일', definition_key: 'google_workspace_oauth2' },
          { resource_type: 'skill', name: '기차 예매', definition_key: 'ktx_account' },
          { resource_type: 'skill', name: '기차 예매', definition_key: 'srt_account' },
        ],
      }),
      shown: [
        [
          '공유된 에이전트에는 개인 계정을 연결할 수 없어 저장하지 못했어요.',
          expect.objectContaining({
            description:
              '내 메일, 기차 예매 연결을 빼거나, 사용자마다 자기 계정을 쓰도록 바꾼 뒤 다시 저장하세요.',
          }),
        ],
      ],
    },
    {
      case: 'reports any other failure to save',
      error: new ApiError(500, 'internal_error', 'no'),
      shown: [['저장에 실패했습니다']],
    },
  ])('$case', async ({ error, shown }) => {
    mockUseAgent.mockReturnValue({ data: fullAgent, isLoading: false })
    mockUseTools.mockReturnValue({ data: mockToolList })
    mockUseTriggers.mockReturnValue({ data: [] })
    mockUpdateAgent.mockRejectedValueOnce(error)
    vi.mocked(toast.success).mockClear()
    vi.mocked(toast.error).mockClear()
    const user = userEvent.setup()
    render(
      <AgentSettingsPage
        params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
      />,
    )
    await user.type(screen.getByDisplayValue('Test Agent'), ' 2')
    await user.click(within(screen.getByRole('banner')).getByRole('button', { name: '저장' }))

    expect(mockUpdateAgent).toHaveBeenCalledOnce()
    expect(vi.mocked(toast.error).mock.calls).toEqual(shown)
    expect(toast.success).not.toHaveBeenCalled()
    expect(screen.getByDisplayValue('Test Agent 2')).toBeInTheDocument()
  })

  it('calls updateAgent when only MCP tool selection changes', async () => {
    mockUseAgent.mockReturnValue({
      data: {
        ...fullAgent,
        tools: [],
        mcp_tools: [],
      },
      isLoading: false,
    })
    mockUseTools.mockReturnValue({ data: [] })
    mockUseAllMcpTools.mockReturnValue({
      data: [
        {
          id: 'mcp-tool-1',
          name: 'Repo Search',
          description: null,
          enabled: true,
          server_id: 'mcp-server-1',
          server_name: 'GitHub MCP',
        },
      ],
      isLoading: false,
    })
    mockUseTriggers.mockReturnValue({ data: [] })
    const user = userEvent.setup()

    render(
      <AgentSettingsPage
        params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
      />,
    )

    const saveButton = screen.getByRole('button', { name: '저장' })
    await waitFor(() => expect(saveButton).toBeDisabled())

    const toolsSkillsBox = screen.getByText('도구·스킬').closest('.rounded-lg')
    expect(toolsSkillsBox).not.toBeNull()
    await user.click(within(toolsSkillsBox as HTMLElement).getByRole('button', { name: '추가' }))
    await user.click(screen.getByRole('tab', { name: /MCP/ }))

    const mcpRow = screen.getByText('Repo Search').closest('.rounded-lg')
    expect(mcpRow).not.toBeNull()
    await user.click(within(mcpRow as HTMLElement).getByRole('button', { name: /Repo Search/ }))

    await user.click(saveButton)

    expect(mockUpdateAgent).toHaveBeenCalledWith(
      expect.objectContaining({ mcp_tool_ids: ['mcp-tool-1'] }),
    )
  })

  it.each(['폼', '비주얼'])(
    'connects the tool a skill lacks from the %s tab and saves it with the agent',
    async (tab) => {
      const skills = [{ id: 'skill-1', name: 'Deep Research' }]
      mockUseAgent.mockReturnValue({ data: { ...fullAgent, skills }, isLoading: false })
      mockUseTools.mockReturnValue({ data: mockToolList })
      mockUseTriggers.mockReturnValue({ data: [] })
      server.use(
        http.get('*/api/agents/agent-1/readiness', () =>
          HttpResponse.json({
            overall: 'limited',
            items: [
              {
                kind: 'skill_tool',
                agent_id: 'agent-1',
                id: 'skill-1',
                name: 'Deep Research',
                required: false,
                result: 'unavailable',
                missing_tools: ['research_search'],
                action: { type: 'link_tool' },
                candidates: [{ kind: 'tool', id: 'tool-2', name: '회사 검색' }],
              },
            ],
          } satisfies AgentReadiness),
        ),
      )
      const user = userEvent.setup()
      render(
        <AgentSettingsPage
          params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
        />,
      )
      await user.click(screen.getByRole('tab', { name: tab }))
      await user.click(await screen.findByRole('button', { name: '회사 검색 연결' }))
      await user.click(within(screen.getByRole('banner')).getByRole('button', { name: '저장' }))

      expect(mockUpdateAgent).toHaveBeenCalledWith(
        expect.objectContaining({ tool_ids: ['tool-1', 'tool-2'] }),
      )
    },
  )

  it('uses the draft-owned runtime policy with the selected model context window', async () => {
    mockUseAgent.mockReturnValue({ data: fullAgent, isLoading: false })
    mockUseModels.mockReturnValue({ data: [{ id: 'model-1', context_window: 128000 }] })
    mockUseTools.mockReturnValue({ data: mockToolList })
    mockUseTriggers.mockReturnValue({ data: [] })
    const user = userEvent.setup()

    render(
      <AgentSettingsPage
        params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
      />,
    )

    await user.click(screen.getByRole('tab', { name: '설정' }))

    expect(screen.getByText('권장 설정')).toBeInTheDocument()
    expect(
      screen.getByText(
        '이미 실행된 대화에는 영향을 주지 않습니다. 아직 실행하지 않은 대화와 새 대화에는 변경된 설정이 적용됩니다.',
      ),
    ).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '직접 설정' }))
    await user.click(screen.getByRole('switch', { name: '할 일 목록 사용' }))
    await user.click(screen.getByRole('button', { name: '검토만' }))
    const balancedButton = screen.getByRole('button', { name: '균형' })
    expect(balancedButton).toBeEnabled()
    await user.click(balancedButton)
    await user.click(within(screen.getByRole('banner')).getByRole('button', { name: '저장' }))

    expect(mockUpdateAgent).toHaveBeenCalledWith(
      expect.objectContaining({
        runtime_policy: {
          version: 1,
          filesystem: { mode: 'inspect' },
          todo: { enabled: false },
          summarization: { mode: 'preset', preset: 'balanced_context_v1' },
        },
      }),
    )
  })

  it('restores the recommended policy through the same settings-page draft', async () => {
    const storedPolicy = {
      version: 1 as const,
      filesystem: { mode: 'artifact_write' as const },
      todo: { enabled: false },
      summarization: { mode: 'auto' as const },
    }
    mockUseAgent.mockReturnValue({
      data: { ...fullAgent, runtime_policy: storedPolicy },
      isLoading: false,
    })
    mockUseTools.mockReturnValue({ data: mockToolList })
    mockUseTriggers.mockReturnValue({ data: [] })
    const user = userEvent.setup()

    render(
      <AgentSettingsPage
        params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
      />,
    )

    await user.click(screen.getByRole('tab', { name: '설정' }))
    expect(screen.getByText('직접 설정', { selector: '[data-slot="badge"]' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '권장 설정 사용' }))
    await user.click(within(screen.getByRole('banner')).getByRole('button', { name: '저장' }))

    expect(mockUpdateAgent).toHaveBeenCalledWith(expect.objectContaining({ runtime_policy: null }))
  })

  it('uses the current agent model context window when the catalog is unavailable', async () => {
    mockUseAgent.mockReturnValue({
      data: {
        ...fullAgent,
        model: { id: 'model-1', display_name: 'GPT-4o', context_window: 64_000 },
      },
      isLoading: false,
    })
    mockUseModels.mockReturnValue({ data: undefined })
    mockUseTools.mockReturnValue({ data: mockToolList })
    mockUseTriggers.mockReturnValue({ data: [] })
    const user = userEvent.setup()

    render(
      <AgentSettingsPage
        params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
      />,
    )

    await user.click(screen.getByRole('tab', { name: '설정' }))
    await user.click(screen.getByRole('button', { name: '직접 설정' }))
    const balancedButton = screen.getByRole('button', { name: '균형' })
    expect(balancedButton).toBeEnabled()
    await user.click(balancedButton)
    await user.click(within(screen.getByRole('banner')).getByRole('button', { name: '저장' }))

    expect(mockUpdateAgent).toHaveBeenCalledWith(
      expect.objectContaining({
        runtime_policy: expect.objectContaining({
          summarization: { mode: 'preset', preset: 'balanced_context_v1' },
        }),
      }),
    )
  })

  it.each([null, 0])(
    'blocks a stale balanced policy without a positive model context window until it is changed',
    async (contextWindow) => {
      const staleBalancedPolicy = {
        version: 1 as const,
        filesystem: { mode: 'artifact_write' as const },
        todo: { enabled: true },
        summarization: { mode: 'preset' as const, preset: 'balanced_context_v1' as const },
      }
      mockUseAgent.mockReturnValue({
        data: { ...fullAgent, runtime_policy: staleBalancedPolicy },
        isLoading: false,
      })
      mockUseModels.mockReturnValue({ data: [{ id: 'model-1', context_window: contextWindow }] })
      mockUseTools.mockReturnValue({ data: mockToolList })
      mockUseTriggers.mockReturnValue({ data: [] })
      const user = userEvent.setup()

      render(
        <AgentSettingsPage
          params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
        />,
      )

      await user.click(screen.getByRole('tab', { name: '설정' }))
      const saveButton = within(screen.getByRole('banner')).getByRole('button', { name: '저장' })
      expect(saveButton).toBeDisabled()
      await user.click(saveButton)
      expect(mockUpdateAgent).not.toHaveBeenCalled()

      await user.click(screen.getByRole('button', { name: '자동' }))
      expect(saveButton).toBeEnabled()
      await user.click(saveButton)
      expect(mockUpdateAgent).toHaveBeenCalledWith(
        expect.objectContaining({
          runtime_policy: expect.objectContaining({ summarization: { mode: 'auto' } }),
        }),
      )
    },
  )

  it('fails closed for a stale balanced policy when the selected model is unknown', async () => {
    const staleBalancedPolicy = {
      version: 1 as const,
      filesystem: { mode: 'artifact_write' as const },
      todo: { enabled: true },
      summarization: { mode: 'preset' as const, preset: 'balanced_context_v1' as const },
    }
    mockUseAgent.mockReturnValue({
      data: {
        ...fullAgent,
        model: null,
        runtime_policy: staleBalancedPolicy,
      },
      isLoading: false,
    })
    mockUseModels.mockReturnValue({ data: undefined })
    mockUseTools.mockReturnValue({ data: mockToolList })
    mockUseTriggers.mockReturnValue({ data: [] })
    const user = userEvent.setup()

    render(
      <AgentSettingsPage
        params={{ agentId: 'agent-1' } as unknown as Promise<{ agentId: string }>}
      />,
    )

    await user.click(screen.getByRole('tab', { name: '설정' }))
    const saveButton = within(screen.getByRole('banner')).getByRole('button', { name: '저장' })
    expect(saveButton).toBeDisabled()
    await user.click(saveButton)
    expect(mockUpdateAgent).not.toHaveBeenCalled()
  })
})
