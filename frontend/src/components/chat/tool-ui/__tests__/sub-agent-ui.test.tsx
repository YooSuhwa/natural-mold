import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, userEvent } from '../../../../../tests/test-utils'
import { SubAgentToolCard } from '../sub-agent-ui'
import type { AgUiSubagentSnapshot } from '@/lib/ag-ui/chat-history-children'

const mocks = vi.hoisted(() => ({
  useAuiState: vi.fn(),
  useSubagentInlinePolicy: vi.fn(),
  useSubagentSnapshot: vi.fn(),
}))

vi.mock('@assistant-ui/react', () => ({
  useAuiState: mocks.useAuiState,
}))

vi.mock('@/components/chat/conversation-context', () => ({
  useChatConversationId: () => 'conversation-1',
}))

vi.mock('@/lib/chat/langgraph-runtime/subagent-runtime', () => ({
  useRequiresProjectedSubagent: () => false,
  useSubagentInlinePolicy: mocks.useSubagentInlinePolicy,
  useSubagentSnapshot: mocks.useSubagentSnapshot,
}))

const researcherSnapshot: AgUiSubagentSnapshot = {
  id: 'tc-task-1',
  name: 'researcher',
  namespace: ['tools:exec-1'],
  parentId: null,
  depth: 0,
  status: 'running',
  taskInput: '시장 자료를 조사해줘',
  output: undefined,
  error: undefined,
  startedAt: new Date('2026-06-13T00:00:00Z'),
  completedAt: null,
  subagentRunId: 'run-1',
  parentMessageId: 'message-1',
  outcome: 'running',
  transcript: [],
  tools: [],
}

function renderCard(statusType = 'running') {
  return render(
    <SubAgentToolCard
      args={{ subagent_type: 'fallback-researcher', description: 'fallback input' }}
      statusType={statusType}
      toolCallId="tc-task-1"
    />,
  )
}

describe('SubAgentToolCard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.useAuiState.mockImplementation(
      (selector: (state: { message: { content: readonly unknown[] } }) => unknown) =>
        selector({
          message: {
            content: [
              { type: 'tool-call', toolName: 'task', toolCallId: 'tc-task-1' },
              { type: 'tool-call', toolName: 'web_search', toolCallId: 'tc-search-1' },
            ],
          },
        }),
    )
    mocks.useSubagentSnapshot.mockReturnValue(researcherSnapshot)
    mocks.useSubagentInlinePolicy.mockReturnValue({
      defaultExpanded: false,
      canRenderInlineDetails: true,
      overflowedLiveDetails: false,
    })
  })

  it('renders the subagent snapshot while collapsed', () => {
    renderCard()

    expect(screen.getByText('researcher')).toBeInTheDocument()
    expect(screen.getByText('시장 자료를 조사해줘')).toBeInTheDocument()
    expect(screen.queryByText('tools:exec-1')).not.toBeInTheDocument()
  })

  it('selects a stable task tool id key from the assistant-ui message snapshot', () => {
    let selected: unknown
    mocks.useAuiState.mockImplementationOnce(
      (selector: (state: { message: { content: readonly unknown[] } }) => unknown) => {
        selected = selector({
          message: {
            content: [
              { type: 'tool-call', toolName: 'task', toolCallId: 'tc-task-1' },
              { type: 'tool-call', toolName: 'task', toolCallId: 'tc-task-2' },
            ],
          },
        })
        return selected
      },
    )

    renderCard()

    expect(selected).toBe('tc-task-1\ntc-task-2')
  })

  it('shows scoped messages and tools only after expansion', async () => {
    mocks.useSubagentSnapshot.mockReturnValue({
      ...researcherSnapshot,
      transcript: [{ id: 'detail-1', text: '조사를 시작했어요' }],
      tools: [{ id: 'tool-1', name: 'web_search' }],
    })

    renderCard()

    expect(screen.queryByText('조사를 시작했어요')).not.toBeInTheDocument()
    expect(screen.queryByText('web_search')).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: /researcher/ }))

    expect(screen.getByText('조사를 시작했어요')).toBeInTheDocument()
    expect(screen.getByText('web_search')).toBeInTheDocument()
  })

  it('falls back to the legacy task tool arguments before discovery arrives', () => {
    mocks.useSubagentSnapshot.mockReturnValue(null)

    renderCard()

    expect(screen.getByText('fallback-researcher')).toBeInTheDocument()
    expect(screen.getByText('fallback input')).toBeInTheDocument()
    expect(screen.queryByText('tools:exec-1')).not.toBeInTheDocument()
  })

  it('keeps a subagent failure inside its card, in words', async () => {
    mocks.useSubagentSnapshot.mockReturnValue({
      ...researcherSnapshot,
      status: 'error',
      outcome: 'failed',
      error: 'Subagent failed.',
      completedAt: new Date('2026-06-13T00:01:00Z'),
    })

    renderCard('complete')

    await userEvent.click(screen.getByRole('button', { name: /researcher/ }))

    expect(screen.getAllByText('맡은 일을 끝내지 못했어요.')).toHaveLength(1)
    expect(document.body).not.toHaveTextContent('Subagent failed.')
    expect(screen.queryByText('문제가 발생했습니다')).not.toBeInTheDocument()
  })
})
