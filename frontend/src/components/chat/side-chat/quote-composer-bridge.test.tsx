import { dispatchMoldyBranchSwitched } from '@/lib/chat/branch-switch-events'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useRef } from 'react'
import { AssistantRuntimeProvider, ComposerPrimitive, useLocalRuntime } from '@assistant-ui/react'
import { describe, expect, it, vi } from 'vitest'
import { ChatConversationContext } from '@/components/chat/conversation-context'
import { useResourceContextComposer } from '@/lib/chat/context/use-resource-context-composer'
import { QuoteComposerBridge } from './quote-composer-bridge'
import { SideChatContext, type SideChatContextValue, type MessageQuote } from './side-chat-context'

vi.mock('next-intl', () => ({ useTranslations: () => (key: string) => key }))

const quote: MessageQuote = {
  kind: 'conversation',
  id: '11111111-1111-4111-8111-111111111111',
  message_id: 'message-1',
  quote: '선택한 문장',
  comment: '댓글',
}
function workspace(): SideChatContextValue {
  return {
    mainId: quote.id,
    mainTitle: '원문',
    sideId: 'side',
    open: true,
    loading: false,
    error: false,
    delivery: null,
    draft: { current: null },
    show: vi.fn(),
    close: vi.fn(),
    deliver: vi.fn(),
    acknowledge: vi.fn(),
  }
}
function Composer({ value }: { value: SideChatContextValue }) {
  const input = useRef<HTMLTextAreaElement>(null)
  const context = useResourceContextComposer(0, value.draft.current?.references)
  return (
    <>
      <QuoteComposerBridge context={context} inputRef={input} />
      <ComposerPrimitive.Input ref={input} aria-label="draft" />
      <button onClick={() => context.add(quote)}>add reference</button>
      <output data-testid="refs">{JSON.stringify(context.references)}</output>
    </>
  )
}
function Harness({ value, run }: { value: SideChatContextValue; run?: (custom: unknown) => void }) {
  const runtime = useLocalRuntime({
    async *run(options) {
      run?.(options.runConfig?.custom)
      yield { content: [{ type: 'text' as const, text: 'Answer' }] }
    },
  })
  return (
    <SideChatContext.Provider value={value}>
      <ChatConversationContext.Provider value="side">
        <AssistantRuntimeProvider runtime={runtime}>
          <Composer value={value} />
        </AssistantRuntimeProvider>
      </ChatConversationContext.Provider>
    </SideChatContext.Provider>
  )
}

describe('quote delivery through official composer', () => {
  it('drops obsolete excerpts only for the switched branch and retains typed text', async () => {
    render(<Harness value={workspace()} />)
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '남길 초안' } })
    fireEvent.click(screen.getByText('add reference'))
    act(() => dispatchMoldyBranchSwitched({ conversationId: 'different', checkpointId: 'other' }))
    expect(screen.getByTestId('refs')).toHaveTextContent(quote.quote)
    act(() => dispatchMoldyBranchSwitched({ conversationId: quote.id, checkpointId: 'next' }))
    await waitFor(() => expect(screen.getByTestId('refs')).not.toHaveTextContent(quote.quote))
    expect(screen.getByRole('textbox')).toHaveValue('남길 초안')
  })
  it('sends More detail with the quoted context instead of an empty reference payload', async () => {
    const run = vi.fn()
    const value = workspace()
    const view = render(<Harness value={value} run={run} />)
    view.rerender(
      <Harness
        run={run}
        value={{
          ...value,
          delivery: {
            id: 1,
            target: 'side',
            reference: quote,
            prompt: '자세히 설명해 주세요.',
          },
        }}
      />,
    )
    await waitFor(() => expect(run).toHaveBeenCalledWith({ resource_context: [quote] }))
    expect(value.acknowledge).toHaveBeenCalledTimes(1)
  })
  it('does not send or replace an existing side draft when delivering an excerpt', async () => {
    const run = vi.fn()
    const value = workspace()
    const view = render(<Harness value={value} run={run} />)
    fireEvent.change(screen.getByRole('textbox', { name: 'draft' }), {
      target: { value: '기존 초안' },
    })
    view.rerender(
      <Harness
        run={run}
        value={{
          ...value,
          delivery: {
            id: 1,
            target: 'side',
            reference: quote,
            prompt: '설명',
          },
        }}
      />,
    )
    await waitFor(() => expect(screen.getByTestId('refs')).toHaveTextContent('선택한 문장'))
    expect(screen.getByRole('textbox', { name: 'draft' })).toHaveValue('기존 초안')
    expect(run).not.toHaveBeenCalled()
  })
  it('preserves the unsent text and references across responsive runtime remounts', async () => {
    const value = workspace()
    const view = render(<Harness value={value} />)
    fireEvent.change(screen.getByRole('textbox', { name: 'draft' }), {
      target: { value: '보존할 초안' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'add reference' }))
    await waitFor(() => expect(screen.getByTestId('refs')).toHaveTextContent('선택한 문장'))
    view.unmount()
    expect(value.draft.current).toEqual({ text: '보존할 초안', references: [quote] })
    render(<Harness value={value} />)
    await waitFor(() =>
      expect(screen.getByRole('textbox', { name: 'draft' })).toHaveValue('보존할 초안'),
    )
    expect(screen.getByTestId('refs')).toHaveTextContent('선택한 문장')
  })
})

it('adds an exact document version and location without auto-sending or replacing the draft', async () => {
  const value = workspace()
  const run = vi.fn()
  const { rerender } = render(<Harness value={value} run={run} />)
  const input = screen.getByLabelText('draft')
  fireEvent.change(input, { target: { value: '여기만 바꿔 줘' } })
  const reference = {
    kind: 'artifact' as const,
    id: quote.id,
    version_id: '11111111-1111-4111-8111-111111111112',
    label: '예약.xlsx',
  }
  rerender(
    <Harness
      value={{
        ...value,
        delivery: {
          id: 33,
          target: 'side',
          reference,
          annotation: {
            sourceId: quote.id,
            reference,
            versionNumber: 3,
            selection: { quote: '100명', sheet: '예약', cells: 'C8', start: 0, end: 4 },
          },
        },
      }}
      run={run}
    />,
  )
  await waitFor(() => expect(screen.getByTestId('refs')).toHaveTextContent('100명'))
  expect(input).toHaveValue('여기만 바꿔 줘')
  expect(JSON.parse(screen.getByTestId('refs').textContent ?? '[]')).toEqual([
    {
      ...reference,
      annotations: {
        version_number: 3,
        items: [{ number: 1, quote: '100명', sheet: '예약', cells: 'C8', start: 0, end: 4 }],
      },
    },
  ])
  expect(run).not.toHaveBeenCalled()
})

it('does not open the keyboard behind a full-screen document when adding to main chat', async () => {
  const host = document.createElement('div')
  host.setAttribute('aria-modal', 'true')
  const reference = {
    kind: 'artifact' as const,
    id: quote.id,
    version_id: quote.id,
    label: '계획.hwpx',
  }
  const value = workspace()
  render(
    <Harness
      value={{
        ...value,
        mainId: 'side',
        sideId: null,
        annotationHost: host,
        delivery: {
          id: 11,
          target: 'main',
          reference,
          annotation: {
            sourceId: 'side',
            reference,
            versionNumber: 2,
            selection: { quote: '제목', start: 0, end: 2, page: 3 },
          },
        },
      }}
    />,
  )
  await waitFor(() => expect(screen.getByTestId('refs')).toHaveTextContent('제목'))
  expect(screen.getByLabelText('draft')).not.toHaveFocus()
})
