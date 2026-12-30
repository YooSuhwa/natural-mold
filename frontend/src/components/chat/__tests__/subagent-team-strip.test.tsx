import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Provider as JotaiProvider, createStore } from 'jotai'
import { describe, expect, it, vi } from 'vitest'
import type { AgUiSubagentSnapshot } from '@/lib/ag-ui/chat-history-children'
import type { ReactNode } from 'react'
import { SubagentTeamStrip } from '../subagent-team-strip'
import { ChatConversationContext } from '../conversation-context'
import { chatRightRailAtom } from '@/lib/stores/chat-right-rail'
import { chatSubagentNamesAtom } from '@/lib/stores/chat-subagent-names'

vi.mock('next-intl', () => ({
  useTranslations: () => (key: string, params?: Record<string, unknown>) =>
    params ? `${key}(${Object.values(params).join('/')})` : key,
}))

const snapshotsMock = vi.hoisted(() => ({ current: [] as readonly AgUiSubagentSnapshot[] }))

vi.mock('@/lib/chat/langgraph-runtime/subagent-runtime', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/lib/chat/langgraph-runtime/subagent-runtime')>()
  return {
    ...actual,
    useSubagentSnapshots: () => snapshotsMock.current,
  }
})

function snapshot(overrides: Partial<AgUiSubagentSnapshot>): AgUiSubagentSnapshot {
  return {
    id: 'call-1',
    name: 'agent_ab12cd34',
    namespace: ['task:1'],
    parentId: null,
    depth: 0,
    status: 'running',
    taskInput: '리서치 해줘',
    output: undefined,
    error: undefined,
    startedAt: new Date('2026-07-04T00:00:00Z'),
    completedAt: null,
    subagentRunId: `run-${overrides.id ?? 'call-1'}`,
    parentMessageId: 'message-1',
    outcome: 'running',
    transcript: [],
    tools: [],
    ...overrides,
  }
}

function renderStrip(store = createStore(), conversationId: string | null = 'conv-1') {
  function Wrapper({ children }: { children: ReactNode }) {
    return (
      <JotaiProvider store={store}>
        <ChatConversationContext.Provider value={conversationId}>
          {children}
        </ChatConversationContext.Provider>
      </JotaiProvider>
    )
  }
  return render(<SubagentTeamStrip />, { wrapper: Wrapper })
}

describe('SubagentTeamStrip', () => {
  it('스냅샷이 없으면 렌더하지 않는다', () => {
    snapshotsMock.current = []
    const { container } = renderStrip()
    expect(container.querySelector('[data-moldy-team-strip]')).toBeNull()
  })

  it('서브에이전트 칩을 상태 dot과 함께 렌더하고 진행 메타를 보여준다', () => {
    snapshotsMock.current = [
      snapshot({ id: 'c1', name: 'Researcher', status: 'running' }),
      snapshot({ id: 'c2', name: 'Writer', status: 'complete', outcome: 'completed' }),
    ]
    renderStrip()
    expect(screen.getByText('Researcher')).toBeInTheDocument()
    expect(screen.getByText('Writer')).toBeInTheDocument()
    expect(screen.getByText('runningMeta(1)')).toBeInTheDocument()
    expect(document.querySelector('[data-moldy-team-chip="running"]')).not.toBeNull()
    expect(document.querySelector('[data-moldy-team-chip="complete"]')).not.toBeNull()
  })

  it('counts a completed durable child once when its live snapshot still says running', () => {
    snapshotsMock.current = [snapshot({ id: 'one', childTaskId: 'child' })]
    render(
      <SubagentTeamStrip
        tasks={[
          {
            id: 'child',
            tool_call_id: 'one',
            run_id: 'parent',
            role: 'writer',
            status: 'completed',
            checkpointed: true,
            created_at: '',
            updated_at: '',
            result: null,
            instructions: [],
          },
        ]}
      />,
    )
    expect(screen.getByText('doneMeta(1/1)')).toBeVisible()
    expect(document.querySelector('[data-moldy-team-chip="running"]')).toBeNull()
  })
  it('실패한 작업은 완료 수에서 제외한다', () => {
    snapshotsMock.current = [
      snapshot({ id: 'c1', status: 'complete', outcome: 'completed' }),
      snapshot({ id: 'c2', status: 'error', outcome: 'failed', error: 'boom' }),
    ]
    renderStrip()
    expect(screen.getByText('doneMeta(1/2)')).toBeInTheDocument()
  })

  it('표시명 맵이 있으면 runtime_name을 display_name으로 치환한다', () => {
    snapshotsMock.current = [snapshot({ id: 'c1', name: 'agent_ab12cd34' })]
    const store = createStore()
    store.set(chatSubagentNamesAtom, { 'conv-1': { agent_ab12cd34: '리서처' } })
    renderStrip(store)
    expect(screen.getByText('리서처')).toBeInTheDocument()
    expect(screen.queryByText('agent_ab12cd34')).not.toBeInTheDocument()
  })

  it('칩 클릭 시 우측 레일 subagent 패널을 연다', async () => {
    const user = userEvent.setup()
    snapshotsMock.current = [snapshot({ id: 'call-9', name: 'Researcher', taskInput: '작업 입력' })]
    const store = createStore()
    renderStrip(store)
    await user.click(screen.getByText('Researcher'))
    expect(store.get(chatRightRailAtom)).toEqual({
      mode: 'subagent',
      subagent: {
        conversationId: 'conv-1',
        toolCallId: 'call-9',
        subagentRunId: 'run-call-9',
        agentName: '',
      },
    })
  })

  it('selects the exact projected run when separate delegations reuse the same tool call id', async () => {
    const user = userEvent.setup()
    const children = ['first', 'second'].map((label) =>
      snapshot({
        id: 'shared-call',
        name: label,
        taskInput: `brief-${label}`,
        subagentRunId: `run-${label}`,
        parentMessageId: `message-${label}`,
      }),
    )
    snapshotsMock.current = children
    const store = createStore()
    renderStrip(store)

    for (const child of children) {
      await user.click(screen.getByRole('button', { name: `chipLabel(${child.name})` }))
      expect(store.get(chatRightRailAtom)).toEqual({
        mode: 'subagent',
        subagent: {
          conversationId: 'conv-1',
          toolCallId: 'shared-call',
          subagentRunId: child.subagentRunId,
          agentName: '',
        },
      })
    }
  })

  it('서브의 서브(depth≥2)만 ↳ 마커를 붙인다 — 직접 위임(depth 1)은 마커 없음', () => {
    snapshotsMock.current = [
      snapshot({ id: 'c1', name: 'agent_parent', depth: 1 }),
      snapshot({ id: 'c2', name: 'agent_child', parentId: 'c1', depth: 2 }),
    ]
    renderStrip()
    expect(screen.getAllByText('↳')).toHaveLength(1)
  })
})

it('distinguishes approval, cancellation and failure from completed siblings', () => {
  snapshotsMock.current = []
  const tasks = (['completed', 'cancelled', 'failed', 'awaiting_approval'] as const).map(
    (status, index) => ({
      id: String(index),
      tool_call_id: String(index),
      run_id: 'parent',
      role: 'writer',
      status,
      checkpointed: true,
      created_at: '',
      updated_at: '',
      result: null,
      instructions: [],
    }),
  )
  render(<SubagentTeamStrip tasks={tasks} />)
  expect(screen.getByText('doneMeta(1/4)')).toBeVisible()
  for (const task of tasks) expect(screen.getByText('status.' + task.status)).toBeVisible()
})
