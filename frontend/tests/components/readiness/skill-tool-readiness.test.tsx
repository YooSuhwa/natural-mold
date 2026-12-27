import { toast } from 'sonner'

import { AgentReadinessGate } from '@/components/readiness/agent-readiness-gate'
import { ReadinessDialog } from '@/components/readiness/readiness-dialog'
import type { AgentReadiness, ReadinessItem } from '@/lib/types/readiness'
import { render, screen, userEvent, waitFor, within } from '../../test-utils'

const readiness = vi.hoisted(() => ({ get: vi.fn(), notifyOwner: vi.fn(), summary: vi.fn() }))
const agents = vi.hoisted(() => ({ get: vi.fn(), update: vi.fn() }))
vi.mock('@/lib/api/readiness', () => ({ readinessApi: readiness }))
vi.mock('@/lib/api/agents', () => ({ agentsApi: agents }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const search = { kind: 'tool' as const, id: 'search', name: '회사 검색' }
const model: ReadinessItem = {
  kind: 'llm_model',
  agent_id: 'agent-1',
  id: 'm-1',
  name: 'Claude',
  required: true,
  result: 'ready',
}
const gap: ReadinessItem = {
  kind: 'skill_tool',
  agent_id: 'agent-1',
  id: 'skill-1',
  name: 'Deep Research',
  required: false,
  result: 'unavailable',
  missing_tools: ['research_search'],
  action: { type: 'link_tool' },
  candidates: [search],
}
const agent = {
  id: 'agent-1',
  updated_at: '2026-12-28T00:00:00Z',
  tools: [{ id: 'web' }],
  mcp_tools: [{ id: 'calendar' }],
  skills: [{ id: 'skill-1' }],
  sub_agents: [],
}

function limited(...items: ReadinessItem[]): AgentReadiness {
  return { overall: 'limited', identity_mode: 'per_user', items: [model, ...items] }
}

async function rowOf(name: string) {
  const row = (await screen.findByText(name)).closest('li')
  expect(row).not.toBeNull()
  return within(row as HTMLElement)
}

describe('스킬에 필요한 도구가 빠진 에이전트', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    agents.get.mockResolvedValue(agent)
    agents.update.mockResolvedValue(agent)
  })

  it('점검 창에서 빠진 도구를 이름으로 알리고 누르면 에이전트에 바로 연결한다', async () => {
    readiness.get
      .mockResolvedValueOnce(limited(gap))
      .mockResolvedValue({ overall: 'ready', items: [model] })
    render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)

    const row = await rowOf('Deep Research')
    expect(
      row.getByText('이 스킬에 필요한 도구가 연결되지 않았어요: 자료 검색'),
    ).toBeInTheDocument()
    expect(row.getByText('연결 필요')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '확인' })).toBeEnabled()

    await userEvent.click(row.getByRole('button', { name: '회사 검색 연결' }))
    await waitFor(() =>
      expect(agents.update).toHaveBeenCalledWith(
        'agent-1',
        {
          tool_ids: ['web', 'search'],
          shown_link_ids: ['web', 'calendar', 'skill-1'],
        },
        agent.updated_at,
      ),
    )
    await waitFor(() => expect(screen.queryByText('Deep Research')).not.toBeInTheDocument())
    expect(toast.success).toHaveBeenCalledWith(expect.stringContaining('회사 검색'))
  })

  it('맞는 도구가 여럿이면 고른 도구만 연결한다', async () => {
    readiness.get.mockResolvedValue(
      limited({
        ...gap,
        candidates: [search, { kind: 'mcp', id: 'remote', name: '사내 · 검색' }],
      }),
    )
    render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)
    const row = await rowOf('Deep Research')
    await userEvent.click(row.getByRole('button', { name: '도구 골라 연결' }))
    await userEvent.click(await screen.findByRole('menuitem', { name: '사내 · 검색' }))
    await waitFor(() =>
      expect(agents.update).toHaveBeenCalledWith(
        'agent-1',
        expect.objectContaining({ mcp_tool_ids: ['calendar', 'remote'] }),
        agent.updated_at,
      ),
    )
    expect(agents.update.mock.calls[0][1]).not.toHaveProperty('tool_ids')
  })

  it('연결하지 못하면 알리고 안내와 버튼을 그대로 둔다', async () => {
    readiness.get.mockResolvedValue(limited(gap))
    agents.update.mockRejectedValue(new Error('stale'))
    render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)
    const row = await rowOf('Deep Research')
    await userEvent.click(row.getByRole('button', { name: '회사 검색 연결' }))
    await waitFor(() => expect(toast.error).toHaveBeenCalled())
    expect(toast.success).not.toHaveBeenCalled()
    await waitFor(() => expect(row.getByRole('button', { name: '회사 검색 연결' })).toBeEnabled())
  })

  it.each([
    {
      title: '붙일 도구가 없으면 도구 화면으로',
      item: { ...gap, candidates: [] },
      text: '이 스킬에 필요한 도구가 연결되지 않았어요: 자료 검색',
      link: ['도구 추가하기', '/tools'],
    },
    {
      title: '스킬이 도구를 골라야 하면 스킬 화면으로',
      item: { ...gap, action: { type: 'open_skill' as const }, candidates: undefined },
      text: '이 스킬이 쓸 도구가 정해지지 않았어요: 자료 검색. 스킬 화면에서 골라 주세요',
      link: ['스킬 열기', '/skills/skill-1'],
    },
    {
      title: '하위 에이전트의 스킬이면 그 에이전트의 설정으로',
      item: { ...gap, agent_id: 'helper' },
      text: '이 스킬에 필요한 도구가 연결되지 않았어요: 자료 검색',
      link: ['설정 열기', '/agents/helper/settings'],
    },
  ])('$title 보낸다', async ({ item, text, link: [name, href] }) => {
    readiness.get.mockResolvedValue(limited(item))
    render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)
    const row = await rowOf('Deep Research')
    expect(row.getByText(text)).toBeInTheDocument()
    expect(row.getByRole('button', { name })).toHaveAttribute('href', href)
    expect(row.queryByRole('button', { name: /연결$/ })).not.toBeInTheDocument()
  })

  it('고칠 수 없는 사람에게는 이유만, 설정을 볼 수 없는 사람에게는 개수만 보여 준다', async () => {
    readiness.get.mockResolvedValue(limited({ ...gap, action: undefined, candidates: undefined }))
    const { unmount } = render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)
    const named = await rowOf('Deep Research')
    expect(named.getByText(/자료 검색/)).toBeInTheDocument()
    expect(named.queryByRole('button')).not.toBeInTheDocument()
    unmount()

    readiness.get.mockResolvedValue(
      limited({ kind: 'skill_tool', count: 1, required: false, result: 'unavailable' }),
    )
    render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)
    const counted = await rowOf('도구가 빠진 스킬 1개')
    expect(counted.getByText('필요한 도구를 쓸 수 없어 일부 기능이 빠져요')).toBeInTheDocument()
    expect(counted.getByText('일부 제외')).toBeInTheDocument()
    expect(counted.queryByText('연결 필요')).not.toBeInTheDocument()
    expect(screen.queryByText(/관리자 점검을 기다리고 있어요/)).not.toBeInTheDocument()
  })

  it('회사가 막은 도구면 연결을 권하지 않고 이유를 알린다', async () => {
    const blocked = (tool: string) => ({
      ...gap,
      missing_tools: undefined,
      blocked_tools: [tool],
      action: undefined,
      candidates: undefined,
    })
    const error = vi.spyOn(console, 'error')
    readiness.get.mockResolvedValue(limited(blocked('research_search'), blocked('tavily_search')))
    const { unmount } = render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)
    const reason = await screen.findByText(
      '회사에서 사용을 막은 도구라 이 스킬이 쓸 수 없어요: 자료 검색',
    )
    const row = within(reason.closest('li') as HTMLElement)
    expect(row.getByText('사용 불가')).toBeInTheDocument()
    expect(row.queryByText('연결 필요')).not.toBeInTheDocument()
    expect(row.queryByRole('button')).not.toBeInTheDocument()
    expect(screen.getAllByText('Deep Research')).toHaveLength(2)
    const sameKey = error.mock.calls.filter(([message]) => String(message).includes('same key'))
    error.mockRestore()
    expect(sameKey).toEqual([])
    unmount()

    readiness.get.mockResolvedValue(limited(blocked('research_search')))
    render(<AgentReadinessGate agentId="agent-1" />)
    expect(
      await screen.findByText(
        'Deep Research 스킬에 필요한 도구를 회사에서 막아 두었어요: 자료 검색',
      ),
    ).toBeInTheDocument()
  })

  it('막힌 스킬이 여럿이어도 대화 화면 위쪽에서 연결하라고 하지 않는다', async () => {
    const blocked = (id: string) => ({
      ...gap,
      id,
      missing_tools: undefined,
      blocked_tools: ['research_search'],
      action: undefined,
      candidates: undefined,
    })
    readiness.get.mockResolvedValue(limited(blocked('skill-1'), blocked('skill-2')))
    render(<AgentReadinessGate agentId="agent-1" />)
    expect(await screen.findByText('필요한 도구를 쓸 수 없는 스킬이 있어요')).toBeInTheDocument()
    expect(screen.queryByText(/연결/)).not.toBeInTheDocument()
  })

  it('한 스킬에 도구가 둘 빠지면 줄을 나눠 보여 준다', async () => {
    const error = vi.spyOn(console, 'error')
    readiness.get.mockResolvedValue(
      limited(gap, { ...gap, missing_tools: ['tavily_search'], candidates: [] }),
    )
    render(<ReadinessDialog open onOpenChange={vi.fn()} agentId="agent-1" />)
    expect(await screen.findAllByText('Deep Research')).toHaveLength(2)
    const sameKey = error.mock.calls.filter(([message]) => String(message).includes('same key'))
    error.mockRestore()
    expect(sameKey).toEqual([])
  })

  it('대화 화면 위쪽에서 이유를 알리고 바로 연결한다', async () => {
    readiness.get
      .mockResolvedValueOnce(limited(gap))
      .mockResolvedValue({ overall: 'ready', items: [model] })
    render(<AgentReadinessGate agentId="agent-1" />)
    expect(
      await screen.findByText('Deep Research 스킬에 필요한 도구가 연결되지 않았어요: 자료 검색'),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '점검 보기' })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '회사 검색 연결' }))
    await waitFor(() => expect(agents.update).toHaveBeenCalledTimes(1))
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: '점검 보기' })).not.toBeInTheDocument(),
    )
  })

  it('다른 항목도 빠지면 대화 화면 위쪽에는 전체 안내만 둔다', async () => {
    readiness.get.mockResolvedValue(
      limited(gap, { kind: 'tool', count: 1, required: false, result: 'no_permission' }),
    )
    render(<AgentReadinessGate agentId="agent-1" />)
    expect(await screen.findByText('일부 항목이 이번 실행에서 빠져요')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '회사 검색 연결' })).not.toBeInTheDocument()
  })
})
