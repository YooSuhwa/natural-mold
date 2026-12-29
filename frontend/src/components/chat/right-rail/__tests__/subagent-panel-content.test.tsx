import { AIMessage } from '@langchain/core/messages'
import { getDefaultStore } from 'jotai'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '../../../../../tests/test-utils'
import { SubagentPanelContent } from '../subagent-panel-content'
import { chatSubagentNamesAtom } from '@/lib/stores/chat-subagent-names'

const mocks = vi.hoisted(() => ({
  useMessages: vi.fn(),
  useToolCalls: vi.fn(),
  useSharedSubagentRuntime: vi.fn(),
}))

vi.mock('@langchain/react', () => ({
  useMessages: mocks.useMessages,
  useToolCalls: mocks.useToolCalls,
}))

vi.mock('@/lib/chat/langgraph-runtime/subagent-runtime', () => ({
  useSharedSubagentRuntime: mocks.useSharedSubagentRuntime,
}))

vi.mock('@/lib/hooks/use-child-tasks', () => ({
  useChildTasks: () => ({ allowLegacyDetails: true }),
}))

const streamToken = { stream: 'shared' }

const subagentSnapshot = {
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
}

describe('SubagentPanelContent', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    getDefaultStore().set(chatSubagentNamesAtom, {})
    mocks.useSharedSubagentRuntime.mockReturnValue(null)
    mocks.useMessages.mockReturnValue([])
    mocks.useToolCalls.mockReturnValue([])
  })

  it('keeps the existing pending panel when no shared LangGraph stream is available', () => {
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
    expect(mocks.useMessages).not.toHaveBeenCalled()
  })

  it('renders scoped subagent messages and tools from the shared stream', () => {
    mocks.useSharedSubagentRuntime.mockReturnValue({
      conversationId: 'conversation-1',
      stream: streamToken,
      subagentsByToolCallId: new Map([['tc-task-1', subagentSnapshot]]),
    })
    mocks.useMessages.mockReturnValue([new AIMessage('세부 메시지')])
    mocks.useToolCalls.mockReturnValue([
      {
        name: 'web_search',
        callId: 'tool-1',
        id: 'tool-1',
        namespace: ['tools:exec-1'],
        input: { query: 'market' },
        args: { query: 'market' },
        output: '검색 완료',
        status: 'finished',
        error: undefined,
      },
    ])

    render(
      <SubagentPanelContent
        payload={{
          conversationId: 'conversation-1',
          toolCallId: 'tc-task-1',
          agentName: 'fallback',
          input: 'fallback input',
        }}
      />,
    )

    expect(mocks.useMessages).toHaveBeenCalledWith(streamToken, subagentSnapshot)
    expect(mocks.useToolCalls).toHaveBeenCalledWith(streamToken, subagentSnapshot)
    expect(screen.getByText('researcher')).toBeInTheDocument()
    expect(screen.getByText('tools:exec-1')).toBeInTheDocument()
    expect(screen.getByText('세부 메시지')).toBeInTheDocument()
    expect(screen.getByText('web_search')).toBeInTheDocument()
    expect(screen.getByText('조사 완료')).toBeInTheDocument()
  })

  it('substitutes the runtime name with the conversation display name when mapped', () => {
    getDefaultStore().set(chatSubagentNamesAtom, {
      'conversation-1': { researcher: '리서치 봇' },
    })
    mocks.useSharedSubagentRuntime.mockReturnValue({
      conversationId: 'conversation-1',
      stream: streamToken,
      subagentsByToolCallId: new Map([['tc-task-1', subagentSnapshot]]),
    })

    render(
      <SubagentPanelContent
        payload={{
          conversationId: 'conversation-1',
          toolCallId: 'tc-task-1',
          agentName: 'fallback',
          input: 'fallback input',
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
