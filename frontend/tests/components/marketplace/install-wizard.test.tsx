import { http, HttpResponse } from 'msw'
import { server } from '../../setup'
import { render, screen, userEvent, waitFor, within } from '../../test-utils'
import { InstallWizard } from '@/components/marketplace/install-wizard'
import type { MarketplaceInstallation, MarketplaceItem } from '@/lib/types/marketplace'

const mockReview = vi.hoisted(() => vi.fn())
const mockInstall = vi.hoisted(() => vi.fn())
const mockUseMarketplaceVersion = vi.hoisted(() => vi.fn())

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
  toast: {
    success: vi.fn(),
    error: vi.fn(),
  },
}))

vi.mock('@/lib/hooks/use-marketplace', () => ({
  useMarketplaceVersion: mockUseMarketplaceVersion,
  useReviewInstallation: mockReview,
  useInstallItem: () => ({ mutateAsync: mockInstall, isPending: false }),
}))

vi.mock('@/lib/hooks/use-credentials', () => ({
  useCredentials: () => ({ data: [], isLoading: false }),
}))

function agentItem(): MarketplaceItem {
  return {
    id: 'item-agent',
    resource_type: 'agent',
    name: 'Research Blueprint',
    slug: 'research-blueprint',
    description: 'Creates a research agent.',
    visibility: 'public',
    status: 'published',
    is_system: false,
    is_listed: true,
    tags: [],
    categories: [],
    locale: 'ko-KR',
    created_at: '2026-05-01T00:00:00Z',
    updated_at: '2026-05-02T00:00:00Z',
    latest_version: {
      id: 'version-agent',
      version_label: 'agent-1',
      version_number: 1,
      content_hash: 'abc123',
      created_at: '2026-05-02T00:00:00Z',
    },
    credential_summary: {
      status: 'none',
      required_count: 0,
      optional_count: 0,
      missing_required_count: 0,
    },
    execution_profile: { support_level: 'ready_python' },
    origin_summary: null,
    publication_summary: {
      state: 'not_published',
      is_listed: true,
      shared_user_count: 0,
    },
    installation: {
      installed: false,
      update_available: false,
      dirty: false,
    },
  }
}

describe('InstallWizard', () => {
  beforeEach(() => {
    mockInstall.mockReset()
    mockUseMarketplaceVersion.mockReset()
    mockUseMarketplaceVersion.mockReturnValue({
      data: { credential_requirements: [] },
      isLoading: false,
    })
  })

  it('does not show the create-from-template link for needs_setup agent installs', async () => {
    const user = userEvent.setup()
    const installation: MarketplaceInstallation = {
      id: 'installation-agent',
      item_id: 'item-agent',
      version_id: 'version-agent',
      resource_type: 'agent',
      installed_agent_blueprint_id: 'blueprint-needs-setup',
      install_status: 'needs_setup',
      is_dirty: false,
      installed_at: '2026-05-02T00:00:00Z',
      updated_at: '2026-05-02T00:00:00Z',
    }
    mockInstall.mockResolvedValue(installation)

    render(<InstallWizard item={agentItem()} open onOpenChange={vi.fn()} />)

    await user.click(screen.getByRole('button', { name: '다음' }))
    await user.click(screen.getByRole('button', { name: '설치' }))

    await waitFor(() => {
      expect(mockInstall).toHaveBeenCalled()
    })
    expect(await screen.findByText('Research Blueprint 설치 완료')).toBeInTheDocument()
    expect(screen.queryByText('블루프린트 열기')).not.toBeInTheDocument()
  })

  it.each(['off', 'enforce'])(
    'names the tools a skill declares and why it needs them (inspection %s)',
    async (mode) => {
      server.use(
        http.get('*/api/skill-intakes/capabilities', () =>
          HttpResponse.json({ mode, sources: ['marketplace'], stopped: false }),
        ),
      )
      const item: MarketplaceItem = {
        ...agentItem(),
        resource_type: 'skill',
        execution_profile: {
          tool_dependencies: [
            'research_search',
            { key: 'inventory', definition_key: 'http_request', reason: '재고를 조회해요' },
            {
              key: 'calendar',
              mcp: { origin: 'https://mcp.example.test', tool: 'create_event' },
              required: false,
            },
          ],
        },
      }
      render(<InstallWizard item={item} open onOpenChange={vi.fn()} />)

      await waitFor(() => expect(screen.getByRole('button', { name: '다음' })).toBeEnabled())
      expect(screen.queryAllByText(/게시된 이름과 버전으로 검사합니다/)).toHaveLength(
        mode === 'enforce' ? 1 : 0,
      )
      const tools = screen.getByRole('list', { name: '사용하는 도구' })
      expect(
        within(tools)
          .getAllByRole('listitem')
          .map((row) => row.textContent),
      ).toEqual([
        '자료 검색조사에 필요한 웹 자료를 찾아요.',
        'inventory (HTTP 요청 보내기)재고를 조회해요',
        'calendar (create_event) (선택)',
      ])
    },
  )

  it('starts a needs_setup item with requirements on the credentials step', () => {
    mockUseMarketplaceVersion.mockReturnValue({
      data: {
        credential_requirements: [
          {
            key: 'openai_api_key',
            definition_key: 'openai',
            required: true,
            label: 'OpenAI API Key',
          },
        ],
      },
      isLoading: false,
    })
    const item: MarketplaceItem = {
      ...agentItem(),
      installation: {
        installed: true,
        installation_id: 'installation-agent',
        installed_resource_id: 'blueprint-needs-setup',
        status: 'needs_setup',
        update_available: false,
        dirty: false,
      },
    }

    render(<InstallWizard item={item} open onOpenChange={vi.fn()} />)

    expect(screen.getByText('자격증명').closest('li')).toHaveAttribute('aria-current', 'step')
    expect(screen.getByText('OpenAI API Key')).toBeInTheDocument()
  })

  it('shows a loading state while the version detail is loading', () => {
    mockUseMarketplaceVersion.mockReturnValue({ data: undefined, isLoading: true })

    render(<InstallWizard item={agentItem()} open onOpenChange={vi.fn()} />)

    expect(screen.getByText('버전 정보를 불러오는 중…')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '다음' })).not.toBeInTheDocument()
  })

  it('버전 로드 실패 시 자격증명 단계로 진행하지 않고 에러와 재시도를 보여준다', async () => {
    const user = userEvent.setup()
    const refetch = vi.fn()
    mockUseMarketplaceVersion.mockReturnValue({
      data: undefined,
      isLoading: false,
      error: new Error('boom'),
      refetch,
    })

    render(<InstallWizard item={agentItem()} open onOpenChange={vi.fn()} />)

    expect(
      screen.getByText(
        '버전 정보를 불러오지 못했습니다. 자격증명 설정 단계를 위해 다시 시도하세요.',
      ),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '다음' })).not.toBeInTheDocument()
    expect(screen.queryByText('버전 정보를 불러오는 중…')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '다시 시도' }))
    expect(refetch).toHaveBeenCalledTimes(1)
  })
})

it('rechecks only explicitly excluded optional paths without installing', async () => {
  const user = userEvent.setup()
  const mutate = vi.fn()
  mockInstall.mockReset()
  mockUseMarketplaceVersion.mockReturnValue({
    data: { id: 'version-agent', payload: { manifest_version: 2 } },
  })
  mockReview.mockReturnValue({
    mutate,
    data: {
      dependencies: [
        { path: 'root', status: 'consent_required', required: true, can_exclude: false },
        { path: 'root/child', status: 'consent_required', required: false, can_exclude: true },
        {
          path: 'root/child/tool',
          status: 'binding_required',
          required: false,
          can_exclude: false,
        },
      ],
      bindings_required: [{ paths: ['root/child/tool'], required: false, operations: ['send'] }],
    },
  })
  render(<InstallWizard item={agentItem()} open onOpenChange={vi.fn()} />)
  const exclude = screen.getByRole('checkbox', { name: 'root/child 제외' })
  expect(screen.getByRole('button', { name: '선택 반영' })).toBeDisabled()
  expect(screen.getAllByRole('checkbox')).toHaveLength(1)
  await user.click(exclude)
  expect(screen.getByRole('status')).toHaveTextContent(
    '선택을 반영해 필요한 연결을 다시 확인하세요.',
  )
  expect(screen.queryByText('root/child/tool')).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '선택 반영' }))
  expect(mutate).toHaveBeenCalledWith({ token: expect.any(String), excludedPaths: ['root/child'] })
  expect(mockInstall).not.toHaveBeenCalled()
})

it('requires fresh consent on reopen and sends the exact reviewed paths once', async () => {
  const user = userEvent.setup()
  mockInstall.mockReset()
  mockInstall.mockResolvedValue({ install_status: 'active', installed_agent_blueprint_id: 'bp' })
  mockUseMarketplaceVersion.mockReturnValue({
    data: { id: 'version-agent', payload: { manifest_version: 2 } },
  })
  const review = {
    enabled: true,
    plan_id: 'plan',
    digest: 'd'.repeat(64),
    client_request_id: 'request',
    choices: {},
    accounts: {},
    bindings: {},
    dependencies: [
      { path: 'root', status: 'consent_required', required: true, can_exclude: false },
      { path: 'root/extra', status: 'excluded', required: false, can_exclude: true },
    ],
  }
  mockReview.mockReturnValue({ data: review, mutate: vi.fn() })
  const view = (open: boolean) => (
    <InstallWizard item={agentItem()} open={open} onOpenChange={vi.fn()} />
  )
  const { rerender } = render(view(true))
  const agree = () => screen.getByRole('button', { name: '선택한 항목과 권한에 동의하고 계속' })
  await user.click(agree())
  expect(mockInstall).not.toHaveBeenCalled()
  rerender(view(false))
  rerender(view(true))
  await user.click(agree())
  await user.click(screen.getByRole('button', { name: '다음' }))
  await user.click(screen.getByRole('button', { name: '설치' }))
  expect(mockInstall).toHaveBeenCalledTimes(1)
  expect(mockInstall).toHaveBeenCalledWith(
    expect.objectContaining({
      plan_id: 'plan',
      digest: review.digest,
      client_request_id: 'request',
      version_id: 'version-agent',
      consents: ['root'],
      bindings: {},
    }),
  )
})

it('keeps installation unavailable while the server has paused review', async () => {
  mockUseMarketplaceVersion.mockReturnValue({
    data: { id: 'version-agent', payload: { manifest_version: 2 } },
  })
  mockReview.mockReturnValue({
    data: {
      enabled: false,
      dependencies: [{ path: 'root', status: 'consent_required', required: true }],
    },
  })
  render(<InstallWizard item={agentItem()} open onOpenChange={vi.fn()} />)
  expect(screen.getByText('현재 새 설치가 중지되어 있습니다.')).toBeVisible()
  expect(screen.queryByRole('button', { name: /동의하고 계속|^설치$/ })).not.toBeInTheDocument()
})
