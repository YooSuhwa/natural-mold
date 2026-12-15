import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import userEvent from '@testing-library/user-event'
import { render, screen } from '../../../../tests/test-utils'
import { ThreadToolProgress, StreamingMessageLoadingIndicator } from '../assistant-message-loading'
import type { RunActivity } from '@/lib/chat/activity-types'

const mocks = vi.hoisted(() => ({
  state: {
    thread: { isRunning: true, messages: [] as unknown[] },
    message: {
      id: 'current-message',
      metadata: { custom: { isStreamingMessage: true as boolean | undefined } } as
        | { custom: { isStreamingMessage: boolean | undefined } }
        | undefined,
      status: undefined as { readonly type?: string } | undefined,
      parts: [] as readonly unknown[],
    },
  },
  useSubagentProgressSummary: vi.fn(),
}))

vi.mock('@assistant-ui/react', () => ({
  AuiIf: ({
    children,
    condition,
  }: {
    children: ReactNode
    condition: (state: typeof mocks.state) => boolean
  }) => (condition(mocks.state) ? <>{children}</> : null),
  useAuiState: (selector: (state: typeof mocks.state) => unknown) => selector(mocks.state),
}))

vi.mock('@/components/chat/witty-loading', () => ({
  WittyLoadingMessage: ({ lastTool }: { lastTool?: string }) => (
    <div data-testid="witty-loading" data-last={lastTool}>
      witty
    </div>
  ),
}))

vi.mock('@/lib/chat/langgraph-runtime/subagent-runtime', () => ({
  useSubagentProgressSummary: mocks.useSubagentProgressSummary,
}))

function activity(overrides: Partial<RunActivity> = {}): RunActivity {
  return {
    id: overrides.id ?? 'activity-1',
    runId: overrides.runId ?? 'run-1',
    kind: overrides.kind ?? 'tool',
    status: overrides.status ?? 'running',
    title: overrides.title ?? 'web_search',
    namespace: overrides.namespace ?? [],
    ...overrides,
  }
}

describe('StreamingMessageLoadingIndicator', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.state.thread.isRunning = true
    mocks.state.thread.messages = []
    mocks.state.message.metadata = { custom: { isStreamingMessage: true } }
    mocks.state.message.status = undefined
    mocks.state.message.parts = []
    mocks.useSubagentProgressSummary.mockReturnValue({
      total: 0,
      running: 0,
      completed: 0,
      failed: 0,
    })
  })

  it('keeps a resumed tool visible after the pending assistant message disappears', () => {
    const tool = activity({ title: 'export_saved_pdf' })
    const view = <ThreadToolProgress activities={[tool]} />
    mocks.state.thread.messages = [{ role: 'assistant', status: { type: 'complete' } }]
    const { rerender } = render(view)
    expect(screen.getByTestId('run-activity-strip')).toHaveTextContent('PDF로 변환 중')
    mocks.state.thread.messages.push({ role: 'assistant', status: { type: 'running' } })
    rerender(<ThreadToolProgress activities={[tool]} />)
    expect(screen.queryByTestId('run-activity-strip')).not.toBeInTheDocument()
    mocks.state.thread.messages = [
      { role: 'assistant', metadata: { custom: { isStreamingMessage: true } } },
    ]
    rerender(<ThreadToolProgress activities={[tool]} />)
    expect(screen.queryByTestId('run-activity-strip')).not.toBeInTheDocument()
    mocks.state.thread.messages = []
    mocks.state.thread.isRunning = false
    rerender(view)
    expect(screen.queryByTestId('run-activity-strip')).not.toBeInTheDocument()
  })

  it('does not carry running status across approvals, cancellation, or completion', () => {
    const { rerender } = render(<ThreadToolProgress activities={[]} />)
    for (const acts of [
      [activity({ status: 'complete' })],
      [activity(), activity({ kind: 'interrupt', status: 'requires_action' })],
      [activity({ status: 'cancelled' })],
      [activity({ terminalRunStatus: 'canceled' })],
    ]) {
      rerender(<ThreadToolProgress activities={acts} />)
      expect(screen.queryByTestId('run-activity-strip')).not.toBeInTheDocument()
    }
  })

  it.each(['export_saved_pdf', 'compose_studio_draft', 'execute_in_skill'])(
    'bridges the wait from a resumed %s result to the next answer without reporting completion',
    (title) => {
      const step = activity({ status: 'complete', title })
      const { rerender } = render(<ThreadToolProgress activities={[step]} />)
      expect(screen.getByTestId('witty-loading')).toHaveAttribute('data-last', title)
      expect(screen.queryByTestId('run-activity-strip')).not.toBeInTheDocument()
      mocks.state.thread.messages = [{ role: 'assistant', status: { type: 'running' } }]
      rerender(<ThreadToolProgress activities={[step]} />)
      expect(screen.queryByTestId('witty-loading')).not.toBeInTheDocument()
      mocks.state.thread.messages = []
      rerender(<ThreadToolProgress activities={[{ ...step, terminalRunStatus: 'completed' }]} />)
      expect(screen.queryByTestId('witty-loading')).not.toBeInTheDocument()
    },
  )

  it('shows witty loading when no semantic activity exists', () => {
    render(<StreamingMessageLoadingIndicator activities={[]} />)

    expect(screen.getByTestId('witty-loading')).toBeInTheDocument()
    expect(screen.queryByTestId('run-activity-strip')).not.toBeInTheDocument()
  })

  it('shows witty loading when assistant-ui marks the message running', () => {
    mocks.state.message.metadata = { custom: { isStreamingMessage: undefined } }
    mocks.state.message.status = { type: 'running' }

    render(<StreamingMessageLoadingIndicator activities={[]} />)

    expect(screen.getByTestId('witty-loading')).toBeInTheDocument()
    expect(screen.queryByTestId('run-activity-strip')).not.toBeInTheDocument()
  })

  it('hides witty loading when semantic activity exists', () => {
    render(<StreamingMessageLoadingIndicator activities={[activity()]} />)

    expect(screen.getByTestId('run-activity-strip')).toBeInTheDocument()
    expect(screen.queryByTestId('witty-loading')).not.toBeInTheDocument()
  })

  it('keeps the clock after an unsuccessful tool while the model continues working', () => {
    render(
      <StreamingMessageLoadingIndicator
        activities={[
          activity({ status: 'error', toolCallId: 'failed' }),
          activity({
            id: 'second',
            title: 'read_studio_reference',
            toolCallId: 'ok',
            status: 'complete',
          }),
        ]}
      />,
    )
    expect(screen.getByTestId('run-activity-strip')).toBeInTheDocument()
    expect(screen.getByTestId('witty-loading')).toBeInTheDocument()
  })

  it('does not describe an earlier completed edit while the latest tool has failed', () => {
    const earlier = activity({
      id: 'first',
      title: 'revise_saved_document',
      toolCallId: 'saved',
      status: 'complete',
    })
    const later = activity({
      id: 'second',
      title: 'inspect_saved_document',
      toolCallId: 'failed',
      status: 'error',
    })
    const view = render(<StreamingMessageLoadingIndicator activities={[earlier]} />)
    expect(screen.getByTestId('witty-loading')).toHaveAttribute(
      'data-last',
      'revise_saved_document',
    )
    view.rerender(<StreamingMessageLoadingIndicator activities={[earlier, later]} />)
    expect(screen.getByTestId('witty-loading')).not.toHaveAttribute('data-last')
    expect(screen.getByTestId('run-activity-strip')).toBeInTheDocument()
  })

  it('hides playful progress while waiting for a decision', () => {
    render(
      <StreamingMessageLoadingIndicator
        activities={[
          activity({
            id: 'run-1:interrupt:one',
            kind: 'interrupt',
            status: 'requires_action',
            title: 'Needs approval',
          }),
          activity({
            id: 'run-1:interrupt:two',
            kind: 'interrupt',
            status: 'requires_action',
            title: 'Needs approval',
          }),
        ]}
      />,
    )

    expect(screen.queryByTestId('witty-loading')).toBeNull()
    expect(screen.queryByTestId('run-activity-strip')).not.toBeInTheDocument()
  })

  it('keeps witty loading when only generic responding and terminal rows exist while streaming', () => {
    render(
      <StreamingMessageLoadingIndicator
        activities={[
          activity({
            id: 'run-1:responding:root',
            kind: 'responding',
            status: 'running',
            title: 'Responding',
          }),
          activity({
            id: 'run-1:responding:old',
            kind: 'responding',
            status: 'complete',
            title: 'Responding',
          }),
          activity({
            id: 'run-1:done:run',
            kind: 'done',
            status: 'complete',
            title: 'Done',
          }),
        ]}
      />,
    )

    expect(screen.queryByTestId('run-activity-strip')).not.toBeInTheDocument()
    expect(screen.getByTestId('witty-loading')).toBeInTheDocument()
    expect(screen.queryByText('응답을 작성하는 중')).not.toBeInTheDocument()
    expect(screen.queryByText('완료됨')).not.toBeInTheDocument()
  })

  it('keeps witty loading once assistant text is visible while streaming', () => {
    mocks.state.message.parts = [{ type: 'text', text: 'Partial assistant response' }]

    render(
      <StreamingMessageLoadingIndicator
        activities={[
          activity({
            id: 'run-1:responding:root',
            kind: 'responding',
            status: 'running',
            title: 'Responding',
          }),
        ]}
      />,
    )

    expect(screen.queryByTestId('run-activity-strip')).not.toBeInTheDocument()
    expect(screen.getByTestId('witty-loading')).toBeInTheDocument()
  })

  it.each([
    ['execute_in_skill', '스킬 실행 중'],
    ['custom_task', '도구 실행 중'],
  ])('names a running action once for %s', (title, label) => {
    render(<StreamingMessageLoadingIndicator activities={[activity({ title })]} />)
    expect(screen.getByText('에이전트 · ' + label)).toBeInTheDocument()
  })

  it('keeps non-text progress visible while assistant text is streaming', () => {
    mocks.state.message.parts = [{ type: 'text', text: 'Partial assistant response' }]

    render(
      <StreamingMessageLoadingIndicator
        activities={[
          activity({
            id: 'run-1:tool:search',
            kind: 'tool',
            status: 'running',
            title: 'web_search',
          }),
        ]}
      />,
    )

    expect(screen.getByTestId('run-activity-strip')).toBeInTheDocument()
    expect(screen.getByText('에이전트 · 웹 검색 중')).toBeInTheDocument()
    expect(screen.queryByTestId('witty-loading')).not.toBeInTheDocument()
  })

  it('keeps completed current-run activity in expanded history while another activity runs', async () => {
    const user = userEvent.setup()
    render(
      <StreamingMessageLoadingIndicator
        activities={[
          activity({
            id: 'run-1:tool:completed-search',
            kind: 'tool',
            status: 'complete',
            title: 'completed_search',
          }),
          activity({
            id: 'run-1:tool:running-fetch',
            kind: 'tool',
            status: 'running',
            title: 'running_fetch',
          }),
        ]}
      />,
    )

    await user.click(screen.getByRole('button', { name: '활동 보기' }))

    expect(screen.getAllByRole('listitem')).toHaveLength(2)
    expect(screen.getAllByText('도구 실행')).toHaveLength(2)
    expect(screen.queryByText(/running_fetch|completed_search/)).toBeNull()
  })

  it('shows the live panel for files but defers todos to the message plan card', () => {
    render(
      <StreamingMessageLoadingIndicator
        activities={[]}
        deepAgentsState={{
          todos: [{ id: 'todo-1', content: 'Plan work', status: 'in_progress' }],
          files: [{ id: 'file-1', name: 'brief.md', path: 'reports/brief.md', sizeBytes: 1200 }],
        }}
      />,
    )

    expect(screen.getByText('파일')).toBeInTheDocument()
    expect(screen.queryByText('작업 목록')).not.toBeInTheDocument()
    expect(screen.queryByText('Plan work')).not.toBeInTheDocument()
    expect(screen.queryByTestId('witty-loading')).not.toBeInTheDocument()
  })

  it('defers a todos-only run to witty loading (todos shown by the message plan card)', () => {
    render(
      <StreamingMessageLoadingIndicator
        activities={[]}
        deepAgentsState={{
          todos: [{ id: 'todo-1', content: 'Plan work', status: 'in_progress' }],
          files: [],
        }}
      />,
    )

    expect(screen.queryByText('작업 목록')).not.toBeInTheDocument()
    expect(screen.getByTestId('witty-loading')).toBeInTheDocument()
  })

  it('renders nothing outside the active streaming message', () => {
    mocks.state.message.metadata = { custom: { isStreamingMessage: undefined } }
    mocks.state.message.status = { type: 'complete' }

    const { container } = render(<StreamingMessageLoadingIndicator activities={[activity()]} />)

    expect(container).toBeEmptyDOMElement()
  })

  it('M6 — a completed message with neither metadata flag nor running status is not streaming', () => {
    mocks.state.message.metadata = undefined
    mocks.state.message.status = { type: 'complete' }

    const { container } = render(<StreamingMessageLoadingIndicator activities={[activity()]} />)

    expect(container).toBeEmptyDOMElement()
  })

  it('scopes subagent progress to inline subagents in the current assistant turn', () => {
    mocks.useSubagentProgressSummary.mockImplementation((toolCallIds: readonly string[]) => {
      if (toolCallIds.includes('tc-current')) {
        return { total: 1, running: 0, completed: 1, failed: 0 }
      }
      return { total: 2, running: 0, completed: 2, failed: 0 }
    })

    render(
      <StreamingMessageLoadingIndicator
        activities={[
          activity({
            id: 'run-1:subagent:tc-current',
            kind: 'subagent',
            toolCallId: 'tc-current',
            status: 'complete',
            title: 'Researcher',
          }),
          activity({
            id: 'run-1:background_subagent:bg-1',
            kind: 'background_subagent',
            status: 'running',
            title: 'Background writer',
          }),
        ]}
      />,
    )

    expect(mocks.useSubagentProgressSummary).toHaveBeenCalledWith(['tc-current'], 'current-message')
    expect(screen.getByText('하위 에이전트 1/1 완료')).toBeInTheDocument()
    expect(screen.queryByText('하위 에이전트 2/2 완료')).not.toBeInTheDocument()
  })

  it('renders background subagent tasks as activity rows distinct from inline progress cards', () => {
    render(
      <StreamingMessageLoadingIndicator
        activities={[
          activity({
            id: 'run-1:background_subagent:bg-1',
            kind: 'background_subagent',
            status: 'running',
            title: 'Background writer',
          }),
        ]}
      />,
    )

    expect(screen.getByTestId('run-activity-strip')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('에이전트 · Background writer 작업 중')
    expect(screen.getByRole('status').closest('[data-kind]')).toHaveAttribute(
      'data-kind',
      'background_subagent',
    )
    expect(
      screen.queryByRole('progressbar', { name: '하위 에이전트 진행률' }),
    ).not.toBeInTheDocument()
  })
})
