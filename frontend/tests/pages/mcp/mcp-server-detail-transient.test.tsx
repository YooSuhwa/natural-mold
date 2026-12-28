import { NextIntlClientProvider } from 'next-intl'
import { toast } from 'sonner'

import enMessages from '../../../messages/en.json'
import { render, screen, userEvent, waitFor } from '../../test-utils'
import { McpServerDetailDialog } from '@/app/mcp-servers/_components/mcp-server-detail-dialog'
import type { McpServer, McpTool } from '@/lib/types/mcp'

const state = vi.hoisted(() => ({
  server: null as unknown,
  error: null as unknown,
  permissions: null as string[] | null,
  org: { enforced: false, capabilities: [] as string[] },
  review: vi.fn(),
  approvalDefault: vi.fn(),
  test: vi.fn(),
  discover: vi.fn(),
  update: vi.fn(),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}))
vi.mock('@/lib/hooks/use-mcp-servers', () => ({
  useMcpServer: () => ({ data: state.server, isLoading: false, error: state.error }),
  useMcpServers: () => ({ data: state.server ? [state.server] : [], isLoading: false }),
  useExportMcpServers: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useUpdateMcpServer: () => ({ mutateAsync: state.update, isPending: false }),
  useDeleteMcpServer: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useTestMcpServer: () => ({ mutateAsync: state.test, isPending: false }),
  useDiscoverMcpTools: () => ({ mutateAsync: state.discover, isPending: false }),
  useReviewMcpTool: () => ({ mutateAsync: state.review, isPending: false, variables: undefined }),
  useSetMcpApprovalDefault: () => ({ mutateAsync: state.approvalDefault, isPending: false }),
}))
vi.mock('@/lib/hooks/use-health', () => ({
  useMcpHealth: () => ({ data: [] }),
  useRunHealthCheck: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))
vi.mock('@/components/shared/health-history-chart', () => ({ HealthHistoryChart: () => null }))
vi.mock('@/components/credential/credential-picker', () => ({
  CredentialPicker: ({ disabled }: { disabled?: boolean }) => (
    <select aria-label="자격 증명" disabled={disabled} />
  ),
}))
vi.mock('@/app/mcp-servers/_components/mcp-server-wizard', () => ({ McpServerWizard: () => null }))
vi.mock('@/app/mcp-servers/_components/mcp-import-dialog', () => ({ McpImportDialog: () => null }))
vi.mock('@/components/marketplace/publish-wizard', () => ({ PublishWizard: () => null }))
vi.mock('@/components/sharing/resource-share-dialog', () => ({ ResourceShareDialog: () => null }))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'me' } }) }))
vi.mock('@/lib/api/resource-permissions', () => ({
  RESOURCE_PERMISSION_BATCH: 100,
  resourcePermissionsApi: {
    list: vi.fn(async (_type: string, ids: string[]) => ({
      items: state.permissions ? ids.map((id) => ({ id, my_permissions: state.permissions })) : [],
    })),
  },
}))
vi.mock('@/lib/api/organizations', () => ({
  meOrganizationsApi: {
    list: vi.fn(async () => [
      {
        id: 'org-1',
        is_active: true,
        roles: [],
        capabilities: state.org.capabilities,
        capabilities_enforced: state.org.enforced,
      },
    ]),
  },
}))

function makeServer(overrides: Partial<McpServer> = {}): McpServer & { tools: McpTool[] } {
  return {
    id: 'mcp-1',
    user_id: 'other',
    name: '사내 MCP',
    description: null,
    transport: 'streamable_http',
    url: 'https://mcp.example.test',
    command: null,
    args: [],
    env_vars: {},
    headers: {},
    credential_id: null,
    status: 'active',
    last_pinged_at: null,
    last_tool_count: 0,
    last_error: null,
    is_system: false,
    health_status: null,
    health_polled_at: null,
    health_message: null,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:00Z',
    tools: [],
    ...overrides,
  }
}

const STORED_TRANSIENT = '일시적으로 연결할 수 없음'
const MANAGER = ['can_use', 'can_view', 'can_edit', 'can_share']
const failed = { success: false, status: 'active', server_info: {}, tool_count: 0, tools: [] }

describe('MCP server detail when a token refresh fails only for now', () => {
  beforeEach(() => {
    state.error = null
    state.server = makeServer({ credential_id: 'cred-1' })
    state.permissions = MANAGER
    state.test.mockReset()
    state.discover.mockReset()
    vi.mocked(toast.error).mockReset()
  })

  it.each([
    ['테스트', 'test'],
    ['도구 새로고침', 'discover'],
  ] as const)(
    '%s says to try again in a moment instead of the stored fragment',
    async (label, action) => {
      state[action].mockResolvedValue({
        ...failed,
        error: STORED_TRANSIENT,
        auth_status: 'transient',
      })
      render(<McpServerDetailDialog serverId="mcp-1" open onOpenChange={vi.fn()} />)

      await userEvent.click(await screen.findByRole('button', { name: label }))

      await waitFor(() =>
        expect(toast.error).toHaveBeenCalledWith(
          '잠시 연결할 수 없어요. 잠시 뒤에 다시 시도해 주세요.',
          { duration: 10000 },
        ),
      )
      expect(toast.error).not.toHaveBeenCalledWith(STORED_TRANSIENT)
    },
  )

  it('says that a server is too slow even after a later failed poll', async () => {
    state.server = makeServer({ status: 'timeout', health_status: 'error' })
    render(<McpServerDetailDialog serverId="mcp-1" open onOpenChange={vi.fn()} />)

    expect(await screen.findByText('응답 시간 초과')).toBeInTheDocument()
  })

  it('saves the call limit of this server, and only for people who may edit it', async () => {
    state.server = makeServer({ call_timeout_seconds: 90 })
    const { unmount } = render(
      <McpServerDetailDialog serverId="mcp-1" open onOpenChange={vi.fn()} />,
    )
    const input = await screen.findByLabelText('도구 응답 제한 시간(초)')
    expect(input).toHaveValue('90')
    await userEvent.clear(input)
    await userEvent.type(input, '120')
    await userEvent.click(screen.getByRole('button', { name: '응답 제한 시간 저장' }))
    expect(state.update).toHaveBeenCalledWith({ id: 'mcp-1', data: { call_timeout_seconds: 120 } })
    unmount()

    state.permissions = ['can_use', 'can_view']
    render(<McpServerDetailDialog serverId="mcp-1" open onOpenChange={vi.fn()} />)
    expect(await screen.findByText('https://mcp.example.test')).toBeInTheDocument()
    expect(screen.queryByLabelText('도구 응답 제한 시간(초)')).not.toBeInTheDocument()
  })

  it('shows no Korean in the English dialog', async () => {
    state.test.mockResolvedValue({ ...failed, error: STORED_TRANSIENT, auth_status: 'transient' })
    render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <McpServerDetailDialog serverId="mcp-1" open onOpenChange={vi.fn()} />
      </NextIntlClientProvider>,
    )

    await userEvent.click(await screen.findByRole('button', { name: 'Test' }))

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        'Couldn’t connect right now. Try again in a moment.',
        { duration: 10000 },
      ),
    )
  })

  it('keeps the server’s message for a refused refresh', async () => {
    state.test.mockResolvedValue({
      ...failed,
      error: 'refresh token revoked',
      auth_status: 'auth_needed',
    })
    render(<McpServerDetailDialog serverId="mcp-1" open onOpenChange={vi.fn()} />)

    await userEvent.click(await screen.findByRole('button', { name: '테스트' }))

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('refresh token revoked', { duration: 10000 }),
    )
  })
})

describe('MCP server detail when the user turned the credential off', () => {
  const STORED_UNUSABLE = '이 자격증명은 비활성 또는 만료 상태라 사용할 수 없어요.'

  beforeEach(() => {
    state.error = null
    state.server = makeServer({ credential_id: 'cred-1' })
    state.permissions = MANAGER
    state.test.mockReset()
    state.discover.mockReset()
    vi.mocked(toast.error).mockReset()
  })

  it.each([
    ['테스트', 'test'],
    ['도구 새로고침', 'discover'],
  ] as const)('%s points to the Credentials page', async (label, action) => {
    state[action].mockResolvedValue({ ...failed, error: STORED_UNUSABLE, auth_status: 'unusable' })
    render(<McpServerDetailDialog serverId="mcp-1" open onOpenChange={vi.fn()} />)

    await userEvent.click(await screen.findByRole('button', { name: label }))

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        '비활성 또는 만료 상태인 자격증명이에요. 자격증명 화면에서 상태를 확인해 주세요.',
        { duration: 10000 },
      ),
    )
    expect(toast.error).not.toHaveBeenCalledWith(STORED_UNUSABLE)
  })

  it('shows no Korean in the English dialog', async () => {
    state.test.mockResolvedValue({ ...failed, error: STORED_UNUSABLE, auth_status: 'unusable' })
    render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <McpServerDetailDialog serverId="mcp-1" open onOpenChange={vi.fn()} />
      </NextIntlClientProvider>,
    )

    await userEvent.click(await screen.findByRole('button', { name: 'Test' }))

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        'This credential is inactive or expired. Check its status on the Credentials page.',
        { duration: 10000 },
      ),
    )
  })
})

describe('MCP server detail when the gateway did not connect to the server', () => {
  const SAID = 'the connection to the server failed because its address is on a private network'
  const PRIVATE =
    '내부망 주소를 쓰는 서버라 연결하지 않았어요. 사내 서버라면 운영자에게 이 서버의 호스트를 허용해 달라고 요청해 주세요.'

  beforeEach(() => {
    state.error = null
    state.server = makeServer()
    state.permissions = MANAGER
    state.test.mockReset()
    state.discover.mockReset()
    vi.mocked(toast.error).mockReset()
  })

  it.each([
    ['테스트', 'test'],
    ['도구 새로고침', 'discover'],
  ] as const)('%s says that the address is private and whom to ask', async (label, action) => {
    state[action].mockResolvedValue({ ...failed, error: SAID, auth_status: 'private_address' })
    render(<McpServerDetailDialog serverId="mcp-1" open onOpenChange={vi.fn()} />)

    await userEvent.click(await screen.findByRole('button', { name: label }))

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(PRIVATE, { duration: 10000 }))
    expect(toast.error).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['unknown_address', '서버 주소를 찾지 못했어요. 주소에 오타가 없는지 확인해 주세요.'],
    [
      'redirected',
      '이 주소는 다른 주소로 이동해서 연결하지 않았어요. 이동한 뒤의 최종 주소를 입력해 주세요.',
    ],
    ['server_unreachable', '서버에 연결하지 못했어요. 주소와 서버 상태를 확인해 주세요.'],
    [
      'gateway_refused',
      'MCP 런타임이 연결을 거절했어요. 문제가 계속되면 운영자에게 문의해 주세요.',
    ],
    [
      'tools_too_large',
      '서버의 도구가 너무 많거나 설명이 너무 길어서 가져오지 않았어요. 서버 관리자에게 도구 수나 설명을 줄여 달라고 요청해 주세요. 서버에서 없어진 도구가 목록에 많이 남아 있다면 서버를 삭제하고 다시 추가해 주세요. 이때 에이전트에 연결한 도구도 함께 빠지므로 다시 연결해야 해요.',
    ],
  ])('explains %s', async (reason, sentence) => {
    state.test.mockResolvedValue({ ...failed, error: SAID, auth_status: reason })
    render(<McpServerDetailDialog serverId="mcp-1" open onOpenChange={vi.fn()} />)

    await userEvent.click(await screen.findByRole('button', { name: '테스트' }))

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(sentence, { duration: 10000 }))
  })

  it('shows no Korean in the English dialog', async () => {
    state.test.mockResolvedValue({ ...failed, error: SAID, auth_status: 'private_address' })
    render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <McpServerDetailDialog serverId="mcp-1" open onOpenChange={vi.fn()} />
      </NextIntlClientProvider>,
    )

    await userEvent.click(await screen.findByRole('button', { name: 'Test' }))

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        'This server is at a private network address, so Moldy did not connect to it. If it is a company server, ask the operator to allow its host.',
        { duration: 10000 },
      ),
    )
  })
})
