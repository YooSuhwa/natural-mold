import { describe, expect, it } from 'vitest'
import { render, screen, userEvent } from '../../../../tests/test-utils'
import { InboxMessageNote } from '../inbox-message-note'

describe('InboxMessageNote', () => {
  it('keeps an incomplete trusted envelope in a collapsed agent note', () => {
    render(<InboxMessageNote message={null} fallbackText="Another con" />)
    expect(screen.getByText('에이전트가 보낸 메시지').closest('details')).not.toHaveAttribute(
      'open',
    )
    expect(screen.getByText('Another con')).toBeInTheDocument()
  })

  it('names the subagent and how it ended, with the result folded away', async () => {
    render(
      <InboxMessageNote
        message={{
          source: 'subagent_result',
          body: 'Three vendors found.',
          agentName: '리서처',
          status: 'success',
        }}
      />,
    )
    const header = screen.getByText('서브에이전트 결과 · 리서처 · 완료')
    const note = header.closest('details')
    expect(note).not.toHaveAttribute('open')
    expect(screen.queryByText('이전 지시의 결과')).toBeNull()

    await userEvent.click(header)
    expect(note).toHaveAttribute('open')
    expect(screen.getByText('Three vendors found.')).toBeInTheDocument()
  })

  it('marks a result that an earlier instruction produced', () => {
    render(
      <InboxMessageNote
        message={{
          source: 'subagent_result',
          body: 'Old answer',
          agentName: '리서처',
          status: 'timeout',
          superseded: true,
        }}
      />,
    )
    expect(screen.getByText('서브에이전트 결과 · 리서처 · 시간 초과')).toBeInTheDocument()
    expect(screen.getByText('이전 지시의 결과')).toBeInTheDocument()
  })

  it('names the other conversation of a request and of a reply', () => {
    render(
      <>
        <InboxMessageNote
          message={{ source: 'conversation_message', body: 'Totals?', fromTitle: '3분기 보고' }}
        />
        <InboxMessageNote
          message={{
            source: 'conversation_reply',
            body: '',
            fromTitle: '3분기 보고',
            status: 'error',
          }}
        />
        <InboxMessageNote message={{ source: 'parent_instruction', body: 'Only local.' }} />
      </>,
    )
    expect(screen.getByText('다른 대화의 요청 · 3분기 보고')).toBeInTheDocument()
    expect(screen.getByText('다른 대화의 회신 · 3분기 보고 · 실패')).toBeInTheDocument()
    expect(screen.getByText('부모 에이전트의 후속 지시')).toBeInTheDocument()
    // A reply that is still arriving has no text yet.
    expect(screen.getByText('내용 없음')).toBeInTheDocument()
  })
})
