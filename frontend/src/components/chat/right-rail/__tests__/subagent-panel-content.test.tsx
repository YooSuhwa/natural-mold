import { getDefaultStore } from 'jotai'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '../../../../../tests/test-utils'
import { SubagentPanelContent } from '../subagent-panel-content'
import type { AgUiSubagentSnapshot } from '@/lib/ag-ui/chat-history-children'
import { chatSubagentNamesAtom } from '@/lib/stores/chat-subagent-names'

const mocks = vi.hoisted(() => ({
  useSharedSubagentRuntime: vi.fn(),
}))

vi.mock('@/lib/chat/langgraph-runtime/subagent-runtime', () => ({
  useSharedSubagentRuntime: mocks.useSharedSubagentRuntime,
}))

vi.mock('@/lib/hooks/use-child-tasks', () => ({
  useChildTasks: () => ({ allowLegacyDetails: true }),
}))

const subagentSnapshot: AgUiSubagentSnapshot = {
  id: 'tc-task-1',
  name: 'researcher',
  namespace: ['tools:exec-1'],
  parentId: null,
  depth: 0,
  status: 'complete',
  taskInput: '시장 자료를 조사해줘',
  output: '조사 완료',
  error: undefined,
  startedAt: new Date('2026-06-13T00:00:00Z'),
  completedAt: new Date('2026-06-13T00:01:00Z'),
  subagentRunId: 'run-1',
  parentMessageId: 'message-1',
  outcome: 'completed',
  transcript: [{ id: 'detail-1', text: '세부 메시지' }],
  tools: [{ id: 'tool-1', name: 'web_search', result: '검색 완료' }],
}

const sharedRuntime = {
  conversationId: 'conversation-1',
  subagentsByRunId: new Map([[subagentSnapshot.subagentRunId, subagentSnapshot]]),
  subagentsByToolCallId: new Map([[subagentSnapshot.id, subagentSnapshot]]),
}

describe('SubagentPanelContent', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    getDefaultStore().set(chatSubagentNamesAtom, {})
    mocks.useSharedSubagentRuntime.mockReturnValue(null)
  })

  it('shows the pending message before the conversation shares its subagents', () => {
    render(
      <SubagentPanelContent
        payload={{
          conversationId: 'conversation-1',
          toolCallId: 'tc-task-1',
          agentName: 'researcher',
          input: '시장 자료를 조사해줘',
        }}
      />,
    )

    expect(
      screen.getByText('하위 에이전트가 작업을 시작하면 진행 상황이 여기에 표시돼요.'),
    ).toBeInTheDocument()
  })

  it('renders the messages and tools of the selected run', () => {
    mocks.useSharedSubagentRuntime.mockReturnValue(sharedRuntime)

    render(
      <SubagentPanelContent
        payload={{
          conversationId: 'conversation-1',
          toolCallId: 'tc-task-1',
          subagentRunId: 'run-1',
          agentName: '',
        }}
      />,
    )

    expect(screen.getByText('researcher')).toBeInTheDocument()
    expect(screen.getByText('시장 자료를 조사해줘')).toBeInTheDocument()
    expect(screen.queryByText('tools:exec-1')).not.toBeInTheDocument()
    expect(screen.getByText('세부 메시지')).toBeInTheDocument()
    expect(screen.getByText('web_search')).toBeInTheDocument()
    expect(screen.getByText('조사 완료')).toBeInTheDocument()
  })

  it('substitutes the runtime name with the conversation display name when mapped', () => {
    getDefaultStore().set(chatSubagentNamesAtom, {
      'conversation-1': { researcher: '리서치 봇' },
    })
    mocks.useSharedSubagentRuntime.mockReturnValue(sharedRuntime)

    render(
      <SubagentPanelContent
        payload={{
          conversationId: 'conversation-1',
          toolCallId: 'tc-task-1',
          subagentRunId: 'run-1',
          agentName: '',
        }}
      />,
    )

    expect(screen.getByText('리서치 봇')).toBeInTheDocument()
    expect(screen.queryByText('researcher')).not.toBeInTheDocument()
  })

  it('says in words that a subagent did not finish its task', () => {
    const child = {
      ...subagentSnapshot,
      status: 'error',
      outcome: 'failed',
      output: undefined,
      error: 'Subagent failed.',
      subagentRunId: 'child-run-1',
      parentMessageId: 'message-1',
      transcript: [],
      tools: [],
    }
    mocks.useSharedSubagentRuntime.mockReturnValue({
      conversationId: 'conversation-1',
      stream: null,
      subagentsByRunId: new Map([['child-run-1', child]]),
      subagentsByToolCallId: new Map([['tc-task-1', child]]),
    })

    render(
      <SubagentPanelContent
        payload={{
          conversationId: 'conversation-1',
          toolCallId: 'tc-task-1',
          subagentRunId: 'child-run-1',
          agentName: '',
        }}
      />,
    )

    expect(screen.getByText('실패')).toBeInTheDocument()
    expect(screen.getByText('맡은 일을 끝내지 못했어요.')).toBeInTheDocument()
    expect(document.body).not.toHaveTextContent('Subagent failed.')
  })
})
