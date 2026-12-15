import { useState } from 'react'
import { cleanup, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import { installChatApi, threadId } from '../../../../tests/ag-ui/ordinary-chat-api'
import { csrfStore } from '@/lib/auth/csrf'
import { AgUiRuntimeSection } from '../ag-ui-runtime-section'
import { SideChatContext, type MessageQuote } from './side-chat-context'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  csrfStore.clear()
})

it('preserves a quoted side draft during hydration and sends it once when the side thread is ready', async () => {
  const quote: MessageQuote = {
    kind: 'conversation',
    id: 'a8843220-be88-4b7b-a871-67c18a399722',
    message_id: 'main-answer',
    message_role: 'assistant',
    quote: '본 대화에서 선택한 문장',
  }
  const text = '선택한 부분을 자세히 알려 주세요.'
  csrfStore.set('synthetic-csrf')
  const api = installChatApi()
  const fetchFixture = window.fetch
  const snapshot = Promise.withResolvers<void>()
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const response = await fetchFixture(input, init)
    if (String(input).includes('/ag-ui/snapshot')) await snapshot.promise
    return response
  })
  const user = userEvent.setup()
  render(
    <SideChatContext.Provider
      value={{
        mainId: quote.id,
        mainTitle: '본 대화',
        sideId: threadId,
        open: true,
        loading: false,
        error: false,
        delivery: { id: 1, target: 'side', reference: quote },
        draft: { current: null },
        show: vi.fn(),
        close: vi.fn(),
        deliver: vi.fn(),
        acknowledge: vi.fn(),
      }}
    >
      <AgUiRuntimeSection
        agentId="synthetic-agent"
        conversationId={threadId}
        serverMessages={[]}
        serverLatestRun={null}
        onRuntimeStatusChange={vi.fn()}
        onStreamEnd={vi.fn()}
        threadProps={{ conversationId: threadId, emptyContent: null, compact: true }}
      />
    </SideChatContext.Provider>,
  )
  try {
    await waitFor(() => expect(api.snapshotReads).toHaveBeenCalled())
    expect(await screen.findByTestId('quote-context-chips')).toBeVisible()
    const field = screen.getByRole('textbox')
    const send = screen.getByRole('button', { name: /^전송$/ })
    await user.type(field, text + '{Enter}')
    expect(send).toBeDisabled()
    expect(field).toHaveValue(text)
    expect(api.commands).toHaveLength(0)

    snapshot.resolve()
    await waitFor(() => expect(send).toBeEnabled())
    await user.keyboard('{Enter}')
    await waitFor(() => expect(api.commands).toHaveLength(1))
    expect(api.commands[0]).toMatchObject({
      threadId,
      messages: [{ role: 'user', content: text }],
      forwardedProps: { moldy: { resourceContext: { resources: [quote] } } },
    })
    expect(api.writes).toEqual([`/api/conversations/${threadId}/ag-ui/runs`])
  } finally {
    snapshot.resolve()
  }
})

it('keeps numbered document comments out of the draft and submits them together once', async () => {
  const reference = {
    kind: 'artifact',
    id: 'a8843220-be88-4b7b-a871-67c18a399722',
    version_id: '9e9d431f-c0a3-4e10-b256-2d85445fd51c',
    label: '계획.hwpx',
  } as const
  const title = { quote: '예약 인원', page: 3, start: 0, end: 5 }
  const caption = { quote: '매출 현황', page: 3, start: 21, end: 26 }
  const text = '두 곳만 수정해 줘'
  const comment = '예약 실적으로 바꿔 줘'
  csrfStore.set('synthetic-csrf')
  const api = installChatApi()
  const user = userEvent.setup()
  const draft = { current: null }
  const context = {
    mainId: threadId,
    mainTitle: '본 대화',
    sideId: null,
    open: false,
    loading: false,
    error: false,
    draft,
    show: vi.fn(),
    close: vi.fn(),
    deliver: vi.fn(),
    acknowledge: vi.fn(),
  }
  function Thread() {
    const [accepted, setAccepted] = useState(0)
    return (
      <AgUiRuntimeSection
        onNewMessageAccepted={() => setAccepted((n) => n + 1)}
        agentId="synthetic-agent"
        conversationId={threadId}
        serverMessages={[]}
        serverLatestRun={null}
        onRuntimeStatusChange={vi.fn()}
        onStreamEnd={vi.fn()}
        threadProps={{
          conversationId: threadId,
          emptyContent: null,
          resourceContextResetKey: accepted,
        }}
      />
    )
  }
  function compose(id: number, selection: typeof title) {
    const annotation = { reference, sourceId: threadId, versionNumber: 4, selection }
    return (
      <SideChatContext.Provider
        value={{ ...context, delivery: { id, target: 'main', reference, annotation } }}
      >
        <Thread />
      </SideChatContext.Provider>
    )
  }
  const ui = render(compose(1, title))
  const comments = () => within(screen.getByRole('dialog', { name: /주석/ }))
  const button = (name: string) => comments().getByRole('button', { name })
  await screen.findByRole('button', { name: '주석 1개' })
  const field = screen.getByRole('textbox')
  await user.click(field)
  await user.paste(text)
  const enterComment = async (value: string) => {
    await user.click(comments().getByRole('textbox', { name: '내 댓글' }))
    await user.paste(value)
  }
  ui.rerender(compose(2, caption))
  await user.click(await screen.findByRole('button', { name: '주석 2개' }))
  expect(await screen.findByText(caption.quote)).toBeVisible()
  await user.click(button('주석 1 댓글 편집'))
  await enterComment(comment)
  await user.click(button('저장'))
  expect(await screen.findByText(comment)).toBeVisible()
  await user.click(button('주석 2 댓글 편집'))
  await enterComment('취소할 댓글')
  await user.click(button('취소'))
  await user.click(button('주석 1 제거'))
  expect(screen.queryByText(title.quote)).toBeNull()
  expect(button('주석 1 댓글 편집')).toBeVisible()
  await user.keyboard('{Escape}')
  ui.rerender(compose(3, title))
  await user.click(await screen.findByRole('button', { name: '주석 2개' }))
  await user.click(button('주석 2 댓글 편집'))
  await enterComment(comment)
  await user.click(button('저장'))
  await user.keyboard('{Escape}')
  expect(field).toHaveValue(text)
  expect(api.commands).toHaveLength(0)
  await user.click(screen.getByRole('button', { name: '전송' }))
  await waitFor(() => expect(api.commands).toHaveLength(1))
  expect(api.commands[0]).toMatchObject({
    threadId,
    messages: [{ role: 'user', content: text }],
    forwardedProps: {
      moldy: {
        resourceContext: {
          resources: [
            {
              ...reference,
              annotations: {
                version_number: 4,
                items: [
                  { ...caption, number: 1 },
                  { ...title, comment, number: 2 },
                ],
              },
            },
          ],
        },
      },
    },
  })
  await waitFor(() => expect(screen.queryByTestId('document-annotations')).toBeNull())
})
