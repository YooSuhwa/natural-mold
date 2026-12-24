import type { ComponentType } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '../../../../../tests/test-utils'

const aui = vi.hoisted(() => ({
  state: {
    thread: { isRunning: false, messages: [] as readonly object[] },
    message: { id: 'answer', isLast: true, parts: [] as readonly object[] },
  },
}))

vi.mock('@assistant-ui/react', async () => ({
  ...(await vi.importActual<typeof import('@assistant-ui/react')>('@assistant-ui/react')),
  useAuiState: (selector: (state: typeof aui.state) => unknown) => selector(aui.state),
}))

const { ToolMessageScope } = await import('../tool-expansion')
const { GenericToolFallback } = await import('../generic-tool-ui')
const { ToolGroupContainer } = await import('../tool-group-container')
const { UserInputUI } = await import('../user-input-ui')
const { SearchToolUI } = await import('../search-tool-ui')
const { PlanToolUI } = await import('../plan-tool-ui')
const { ReadFileToolUI, WriteFileToolUI, EditFileToolUI } = await import('../code-tool-ui')

const complete = { type: 'complete', reason: 'unknown' }

function show(Card: unknown, props: object) {
  const Component = Card as ComponentType<Record<string, unknown>>
  return render(
    <ToolMessageScope>
      <Component toolCallId="call" status={complete} {...props} />
    </ToolMessageScope>,
  )
}

const cards: [string, unknown, object][] = [
  [
    'a generic tool',
    GenericToolFallback,
    { toolName: 'gmail_send', args: { to: 'a@example.com' } },
  ],
  ['a question', UserInputUI, { toolName: 'ask_user', args: { question: '언제 보낼까요?' } }],
  ['a search', SearchToolUI, { toolName: 'naver_search_blog', args: { query: '날씨' } }],
  ['a plan', PlanToolUI, { toolName: 'write_todos', args: { todos: [{ content: '조사' }] } }],
  ['a file read', ReadFileToolUI, { toolName: 'read_file', args: { path: 'a.md' } }],
  ['a file write', WriteFileToolUI, { toolName: 'write_file', args: { path: 'a.md' } }],
  ['a file edit', EditFileToolUI, { toolName: 'edit_file', args: { path: 'a.md' } }],
]

describe('a tool call that never got a result', () => {
  beforeEach(() => {
    aui.state.thread.isRunning = false
    aui.state.message = { id: 'answer', isLast: true, parts: [] }
  })

  it.each(cards)('does not look finished on %s', (_name, Card, props) => {
    const { container } = show(Card, props)
    expect(screen.getByText(/결과 미확인|답변을 받지 못함/)).toBeVisible()
    expect(screen.queryByText(/완료/)).not.toBeInTheDocument()
    expect(container.querySelector('.text-status-success, .moldy-status-success')).toBeNull()
  })

  it.each(cards)('still looks finished once a result arrived on %s', (_name, Card, props) => {
    show(Card, { ...props, result: '' })
    expect(screen.queryByText(/결과 미확인|답변을 받지 못함/)).not.toBeInTheDocument()
  })

  it('is shown as running while its run is still going', () => {
    aui.state.thread.isRunning = true
    show(GenericToolFallback, cards[0][2])
    expect(screen.getByText('호출 중...')).toBeVisible()
  })

  it('is not shown as running by a later run', () => {
    aui.state.thread.isRunning = true
    aui.state.message.isLast = false
    aui.state.thread.messages = [
      { id: 'answer', role: 'assistant', content: [{}] },
      { id: 'next', role: 'user', content: [{}] },
      { id: 'pending', role: 'assistant', content: [] },
    ]
    show(GenericToolFallback, cards[0][2])
    expect(screen.getByText('결과 미확인')).toBeVisible()
  })

  it('is counted in the header of a group', () => {
    aui.state.message.parts = [
      { type: 'tool-call', status: complete },
      { type: 'tool-call', status: complete, result: 'sent' },
    ]
    const { container } = render(
      <ToolMessageScope>
        <ToolGroupContainer toolName="gmail_send" count={2} running={false} indices={[0, 1]}>
          <p>child</p>
        </ToolGroupContainer>
      </ToolMessageScope>,
    )
    expect(screen.getByText('2회 중 1회 결과 미확인')).toBeVisible()
    expect(container.querySelector('.text-status-success')).toBeNull()
  })

  it('is not counted while an approval is pending', () => {
    aui.state.message.parts = [
      { type: 'tool-call', status: { type: 'requires-action' } },
      { type: 'tool-call', status: complete, result: 'sent' },
    ]
    render(
      <ToolMessageScope>
        <ToolGroupContainer toolName="gmail_send" count={2} running={false} indices={[0, 1]}>
          <p>child</p>
        </ToolGroupContainer>
      </ToolMessageScope>,
    )
    expect(screen.getByText('2회')).toBeVisible()
  })
})
