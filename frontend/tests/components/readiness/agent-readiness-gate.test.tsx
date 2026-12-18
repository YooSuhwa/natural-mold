import { act } from '@testing-library/react'

import { AgentReadinessGate } from '@/components/readiness/agent-readiness-gate'
import { announceAgentNotReady } from '@/lib/chat/agent-not-ready-signal'
import { render, screen, userEvent } from '../../test-utils'

const readiness = vi.hoisted(() => ({ get: vi.fn(), notifyOwner: vi.fn(), summary: vi.fn() }))
vi.mock('@/lib/api/readiness', () => ({ readinessApi: readiness }))

const blocked = {
  overall: 'blocked',
  items: [{ kind: 'tool', count: 1, required: true, result: 'no_permission' }],
}

describe('AgentReadinessGate (S21 on the chat screen)', () => {
  beforeEach(() => vi.clearAllMocks())

  it('shows nothing for a ready agent', async () => {
    readiness.get.mockResolvedValue({ overall: 'ready', items: [] })
    render(<AgentReadinessGate agentId="agent-1" />)
    await act(async () => {})
    expect(screen.queryByRole('button', { name: '점검 보기' })).not.toBeInTheDocument()
  })

  it('folds a not-ready agent into a card and opens the panel on 409 agent_not_ready', async () => {
    readiness.get.mockResolvedValue(blocked)
    render(<AgentReadinessGate agentId="agent-1" agentName="영업 리포트" />)
    expect(await screen.findByText('지금은 이 에이전트를 쓸 수 없어요')).toBeInTheDocument()
    act(() => announceAgentNotReady({ details: null, agentId: 'side-chat-agent' }))
    expect(screen.queryByText('영업 리포트 시작 전 점검')).not.toBeInTheDocument()
    act(() => announceAgentNotReady({ details: null, agentId: 'agent-1' }))
    expect(await screen.findByText('영업 리포트 시작 전 점검')).toBeInTheDocument()
    expect(
      await screen.findByText('필수 항목을 쓸 수 없어 대화를 시작할 수 없어요'),
    ).toBeInTheDocument()
  })
})

it('separates search accounts and availability from chat readiness', async () => {
  readiness.get.mockResolvedValue({
    overall: 'ready',
    items: [
      {
        agent_id: 'agent-1',
        id: 'search',
        name: '조사',
        kind: 'tool',
        required: false,
        result: 'ready',
        search_accounts: { tavily: false, searxng: true },
      },
      {
        agent_id: 'agent-1',
        id: 'news',
        name: '뉴스',
        kind: 'tool',
        required: false,
        result: 'ready',
        search_accounts: { owner: true },
      },
    ],
  })
  const user = userEvent.setup()
  render(<AgentReadinessGate agentId="agent-1" />)
  await user.click(await screen.findByRole('button', { name: '검색 연결과 비용' }))
  expect(await screen.findByText('Tavily · 회사 부담 · 사용 불가')).toBeInTheDocument()
  expect(screen.getByText('SearXNG · 조직 승인 주소 · 사용 가능')).toBeInTheDocument()
  expect(screen.getByText('소유자 계정 · 사용 가능')).toBeInTheDocument()
  expect(screen.queryByText('모든 항목을 바로 쓸 수 있어요')).not.toBeInTheDocument()
  expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
})
