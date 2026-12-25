import { toast } from 'sonner'

import { ReadinessDialog } from '@/components/readiness/readiness-dialog'
import type { AgentReadiness } from '@/lib/types/readiness'
import { render, screen, userEvent, waitFor, within } from '../../test-utils'

const readiness = vi.hoisted(() => ({ get: vi.fn(), notifyOwner: vi.fn(), summary: vi.fn() }))
const bindings = vi.hoisted(() => ({ bind: vi.fn(), list: vi.fn(), unbind: vi.fn() }))
const credentials = vi.hoisted(() => ({ list: vi.fn() }))
vi.mock('@/lib/api/readiness', () => ({ readinessApi: readiness }))
vi.mock('@/lib/api/credential-bindings', () => ({ credentialBindingsApi: bindings }))
vi.mock('@/lib/api/credentials', () => ({ credentialsApi: credentials, systemCredentialsApi: {} }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const body: AgentReadiness = {
  overall: 'needs_connection',
  identity_mode: 'per_user',
  items: [
    {
      kind: 'mcp_server',
      id: 'srv-1',
      name: 'Slack',
      required: true,
      result: 'connect_by_me',
      credential: { mode: 'per_user', status: 'missing', definition_key: 'http_bearer' },
      action: { type: 'connect' },
    },
    {
      kind: 'tool',
      name: 'ERP 잔여 연차 조회',
      required: false,
      result: 'owner_must_connect',
      action: { type: 'notify_owner' },
    },
    {
      kind: 'tool',
      count: 1,
      required: false,
      result: 'no_permission',
      action: { type: 'request_access', via: 'agent_manager' },
    },
  ],
}

function credential(id: string, name: string, definition_key: string) {
  return { id, name, definition_key, status: 'active', is_system: false, user_id: 'me' }
}

describe('ReadinessDialog (S21) and the per-user connection dialog (S23)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    readiness.get.mockResolvedValue(body)
    credentials.list.mockResolvedValue([
      credential('c-1', '내 Slack', 'http_bearer'),
      credential('c-2', '다른 키', 'naver_search'),
    ])
  })

  it('opens the settings of the agent whose key does not fit its model', async () => {
    readiness.get.mockResolvedValue({
      ...body,
      items: [
        {
          kind: 'llm_model',
          agent_id: 'helper',
          name: 'Claude',
          required: true,
          result: 'connect_by_me',
          credential: { mode: 'shared', status: 'unusable' },
        },
      ],
    })
    render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)
    expect(await screen.findByText(/이 모델과 다른 제공자의 키예요/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '설정 열기' })).toHaveAttribute(
      'href',
      '/agents/helper/settings',
    )
  })

  it('says the owner has to choose the key again when it is not the viewer’s', async () => {
    readiness.get.mockResolvedValue({
      ...body,
      items: [
        {
          kind: 'llm_model',
          agent_id: 'agent-1',
          name: 'Claude',
          required: true,
          result: 'owner_must_connect',
          credential: { mode: 'shared', status: 'unusable' },
        },
      ],
    })
    render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)
    expect(
      await screen.findByText(/소유자가 에이전트 설정에서 다시 골라야 해요/),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '소유자에게 알림' })).not.toBeInTheDocument()
  })

  it('lists every item with its state and keeps start off until required items connect', async () => {
    render(
      <ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" agentName="인사 도우미" />,
    )
    expect(await screen.findByText('Slack')).toBeInTheDocument()
    expect(screen.getByText('인사 도우미 시작 전 점검')).toBeInTheDocument()
    expect(screen.getByText('필수 항목 1개를 연결하면 바로 쓸 수 있어요')).toBeInTheDocument()
    expect(screen.getByText('도구 1개')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '확인', exact: true })).toBeDisabled()
  })

  it('connects my credential of the required type to the per-user resource', async () => {
    bindings.bind.mockResolvedValue({ id: 'b-1' })
    const onConnected = vi.fn()
    render(
      <ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" onConnected={onConnected} />,
    )
    await userEvent.click(await screen.findByRole('button', { name: '연결하기' }))
    expect(await screen.findByText('내 Slack')).toBeInTheDocument()
    expect(screen.queryByText('다른 키')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '내 Slack 연결' }))
    await waitFor(() => expect(bindings.bind).toHaveBeenCalledWith('mcp_server', 'srv-1', 'c-1'))
    expect(toast.success).toHaveBeenCalledWith('연결했어요')
    expect(onConnected).toHaveBeenCalled()
    await waitFor(() => expect(readiness.get).toHaveBeenCalledTimes(2))
  })

  it('notifies the owner once and requests access for counted items via the agent', async () => {
    readiness.notifyOwner.mockResolvedValue({ notified: 1 })
    render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)
    await userEvent.click(await screen.findByRole('button', { name: '소유자에게 알림' }))
    await waitFor(() => expect(readiness.notifyOwner).toHaveBeenCalledWith('agent-1'))
    expect(await screen.findByRole('button', { name: '알렸어요' })).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: '권한 요청' }))
    expect(await screen.findByRole('button', { name: '요청 보내기' })).toBeInTheDocument()
  })

  it('keeps the notify button when no notice could be written', async () => {
    readiness.notifyOwner.mockResolvedValue({ notified: 0 })
    render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)
    await userEvent.click(await screen.findByRole('button', { name: '소유자에게 알림' }))
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        '소유자에게 알리지 못했어요. 소유자 계정을 확인할 수 없어요.',
      ),
    )
    expect(screen.getByRole('button', { name: '소유자에게 알림' })).toBeEnabled()
  })

  it('tells which middleware blocks the run and which one is only left out', async () => {
    readiness.get.mockResolvedValue({
      overall: 'blocked',
      identity_mode: 'per_user',
      items: [
        {
          kind: 'middleware',
          name: 'OpenAI 콘텐츠 모더레이션',
          required: true,
          result: 'unavailable',
        },
        { kind: 'middleware', name: '쉘 명령어 실행', required: false, result: 'unavailable' },
      ],
    } satisfies AgentReadiness)
    render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)

    const row = async (name: string) => {
      const item = (await screen.findByText(name)).closest('li')
      expect(item).not.toBeNull()
      return within(item as HTMLElement)
    }
    const moderation = await row('OpenAI 콘텐츠 모더레이션')
    expect(moderation.getByText(/이 보조 기능 설정으로는 실행할 수 없어요/)).toBeInTheDocument()
    expect(moderation.getByText(/필수/)).toBeInTheDocument()
    const shell = await row('쉘 명령어 실행')
    expect(shell.getByText(/이 보조 기능은 실행할 때 빠져요/)).toBeInTheDocument()
    expect(shell.getByText(/선택/)).toBeInTheDocument()
    expect(screen.queryByText(/관리자 점검을 기다리고 있어요/)).not.toBeInTheDocument()
  })

  it('names the MCP tools a server no longer lists and how to fix them', async () => {
    readiness.get.mockResolvedValue({
      overall: 'blocked',
      identity_mode: 'per_user',
      items: [
        {
          kind: 'mcp_server',
          id: 'srv-1',
          name: 'Notion',
          required: true,
          result: 'unavailable',
          missing_tools: ['crawl', 'fetch'],
        },
        { kind: 'mcp_server', id: 'srv-2', name: 'Jira', required: false, result: 'unavailable' },
      ],
    } satisfies AgentReadiness)
    render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)

    const row = async (name: string) => {
      const item = (await screen.findByText(name)).closest('li')
      expect(item).not.toBeNull()
      return within(item as HTMLElement)
    }
    const notion = await row('Notion')
    expect(
      notion.getByText(
        '서버가 더 이상 제공하지 않는 도구예요: crawl, fetch. MCP 서버 화면에서 도구를 새로고침하거나 에이전트에서 빼야 해요 · 필수',
      ),
    ).toBeInTheDocument()
    const jira = await row('Jira')
    expect(jira.getByText(/관리자 점검을 기다리고 있어요/)).toBeInTheDocument()
  })

  it('shows the missing tools of a server apart from its switched-off ones', async () => {
    const error = vi.spyOn(console, 'error')
    readiness.get.mockResolvedValue({
      overall: 'blocked',
      identity_mode: 'per_user',
      items: [
        {
          kind: 'mcp_server',
          id: 'srv-1',
          name: 'Notion',
          required: false,
          result: 'unavailable',
          missing_tools: ['fetch'],
        },
        { kind: 'mcp_server', id: 'srv-1', name: 'Notion', required: true, result: 'unavailable' },
      ],
    } satisfies AgentReadiness)
    render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)

    const [missing, switchedOff] = (await screen.findAllByText('Notion')).map((name) =>
      within(name.closest('li') as HTMLElement),
    )
    expect(
      missing.getByText(
        '서버가 더 이상 제공하지 않는 도구예요: fetch. MCP 서버 화면에서 도구를 새로고침하거나 에이전트에서 빼야 해요 · 선택',
      ),
    ).toBeInTheDocument()
    expect(switchedOff.getByText('관리자 점검을 기다리고 있어요 · 필수')).toBeInTheDocument()
    const sameKey = error.mock.calls.filter(([message]) => String(message).includes('same key'))
    error.mockRestore()
    expect(sameKey).toEqual([])
  })

  it('shows a parent and its subagent apart when both link one server', async () => {
    const error = vi.spyOn(console, 'error')
    const missing = (agentId: string, tool: string) => ({
      kind: 'mcp_server' as const,
      id: 'srv-1',
      agent_id: agentId,
      name: 'Notion',
      required: true,
      result: 'unavailable' as const,
      missing_tools: [tool],
    })
    readiness.get.mockResolvedValue({
      overall: 'blocked',
      identity_mode: 'per_user',
      items: [missing('agent-1', 'fetch'), missing('sub-1', 'crawl')],
    } satisfies AgentReadiness)
    render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)

    expect(await screen.findByText(/제공하지 않는 도구예요: fetch\./)).toBeInTheDocument()
    expect(screen.getByText(/제공하지 않는 도구예요: crawl\./)).toBeInTheDocument()
    const sameKey = error.mock.calls.filter(([message]) => String(message).includes('same key'))
    error.mockRestore()
    expect(sameKey).toEqual([])
  })

  it('keeps rows without an agent id apart when the settings are hidden', async () => {
    const error = vi.spyOn(console, 'error')
    readiness.get.mockResolvedValue({ ...body, items: [body.items[0], body.items[0]] })
    render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)

    expect(await screen.findAllByRole('button', { name: '연결하기' })).toHaveLength(2)
    const sameKey = error.mock.calls.filter(([message]) => String(message).includes('same key'))
    error.mockRestore()
    expect(sameKey).toEqual([])
  })

  it('offers a retry when the check cannot be loaded', async () => {
    readiness.get.mockRejectedValue(new Error('down'))
    render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)
    expect(await screen.findByText('점검 결과를 불러오지 못했어요')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '다시 시도' })).toBeInTheDocument()
  })
})
