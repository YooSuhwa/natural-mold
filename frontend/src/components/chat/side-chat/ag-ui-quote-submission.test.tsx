import { useState } from 'react'
import { cleanup, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import { installChatApi, threadId } from '../../../../tests/ag-ui/ordinary-chat-api'
import { csrfStore } from '@/lib/auth/csrf'
import { AgUiRuntimeSection } from '../ag-ui-runtime-section'
import type { DocumentNote } from '@/lib/chat/context/document-annotations'
import { DocumentAnnotationChip } from './document-annotation-chip'
import { SideChatContext, type MessageQuote, type SideChatContextValue } from './side-chat-context'

const quote: MessageQuote = {
  kind: 'conversation',
  id: 'a8843220-be88-4b7b-a871-67c18a399722',
  message_id: 'main-answer',
  message_role: 'assistant',
  quote: '본 대화에서 선택한 문장',
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  csrfStore.clear()
})

it('preserves a quoted side draft during hydration and sends it once when the side thread is ready', async () => {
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

it('leaves a quoted prompt in the message box while a request waits for an answer', async () => {
  csrfStore.set('synthetic-csrf')
  const api = installChatApi()
  const user = userEvent.setup()
  const acknowledge = vi.fn()
  const chat = (delivery: SideChatContextValue['delivery']) => (
    <SideChatContext.Provider
      value={{
        mainId: quote.id,
        mainTitle: '본 대화',
        sideId: threadId,
        open: true,
        loading: false,
        error: false,
        delivery,
        draft: { current: null },
        show: vi.fn(),
        close: vi.fn(),
        deliver: vi.fn(),
        acknowledge,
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
    </SideChatContext.Provider>
  )
  const view = render(chat(null))
  await user.type(await screen.findByRole('textbox'), '보고서를 만들어 줘{Enter}')
  expect(await screen.findByRole('button', { name: '승인' })).toBeVisible()

  view.rerender(chat({ id: 1, target: 'side', reference: quote, prompt: '자세히 설명해 줘' }))
  await waitFor(() => expect(acknowledge).toHaveBeenCalledOnce())
  expect(screen.getByRole('textbox')).toHaveValue('자세히 설명해 줘')
  expect(screen.getByTestId('quote-context-chips')).toBeVisible()
  expect(api.commands).toHaveLength(1)
})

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

it('saves, cancels and renumbers document comments before submission', async () => {
  const user = userEvent.setup()
  const initial = [title, caption].map((selection) => ({
    reference,
    selection,
    sourceId: threadId,
    versionNumber: 4,
  }))
  const changed = vi.fn()
  function Editor() {
    const [notes, setNotes] = useState<readonly DocumentNote[]>(initial)
    return (
      <DocumentAnnotationChip
        notes={notes}
        onChange={(next) => {
          changed(next)
          setNotes(next)
          return true
        }}
      />
    )
  }
  render(<Editor />)
  await user.click(screen.getByRole('button', { name: '주석 2개' }))
  const panel = within(await screen.findByRole('dialog', { name: /주석/ }))
  const click = (name: string) => user.click(panel.getByRole('button', { name }))
  const edit = async (number: number, value: string) => {
    await click(`주석 ${number} 댓글 편집`)
    await user.click(panel.getByRole('textbox', { name: '내 댓글' }))
    await user.paste(value)
  }
  expect(panel.getByText(caption.quote)).toBeVisible()
  await edit(1, comment)
  await click('저장')
  expect(await panel.findByText(comment)).toBeVisible()
  await edit(2, '취소할 댓글')
  await click('취소')
  expect(panel.queryByText('취소할 댓글')).toBeNull()
  expect(changed).toHaveBeenCalledTimes(1)
  await click('주석 1 제거')
  expect(panel.queryByText(title.quote)).toBeNull()
  expect(panel.getByRole('button', { name: '주석 1 댓글 편집' })).toBeVisible()
  expect(changed).toHaveBeenLastCalledWith([initial[1]])
  expect(changed).toHaveBeenCalledTimes(2)
  await user.keyboard('{Escape}')
  expect(screen.queryByRole('dialog', { name: /주석/ })).toBeNull()
})

it.each([false, true])(
  'keeps numbered document comments out of the draft and submits them together once (delayed response: %s)',
  async (delayed) => {
    csrfStore.set('synthetic-csrf')
    const api = installChatApi()
    const user = userEvent.setup()
    const acceptedOnce = vi.fn()
    const release = Promise.withResolvers<void>()
    const pending = vi.fn()
    const fetchFixture = window.fetch
    if (delayed) {
      vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
        const response = await fetchFixture(input, init)
        if (
          init?.method === 'POST' &&
          new URL(
            input instanceof Request ? input.url : String(input),
            'http://localhost',
          ).pathname.endsWith('/ag-ui/runs')
        ) {
          pending()
          await release.promise
        }
        return response
      })
    }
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
          onNewMessageAccepted={() => {
            acceptedOnce()
            setAccepted((n) => n + 1)
          }}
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

    const ui = render(compose(1, caption))
    const chip = () => within(screen.getByTestId('document-annotations'))
    await screen.findByTestId('document-annotations')
    expect(chip().getByRole('button', { name: '주석 1개' })).toBeVisible()
    const field = screen.getByRole('textbox')
    await user.click(field)
    await user.paste(text)
    ui.rerender(compose(2, title))
    await user.click(await chip().findByRole('button', { name: '주석 2개' }))
    const dialog = await screen.findByRole('dialog', { name: /주석/ })
    const panel = within(dialog)
    await user.click(panel.getByRole('button', { name: '주석 2 댓글 편집' }))
    await user.click(panel.getByRole('textbox', { name: '내 댓글' }))
    await user.paste(comment)
    await user.click(panel.getByRole('button', { name: '저장' }))
    expect(await panel.findByText(comment)).toBeVisible()
    await user.keyboard('{Escape}')
    await waitFor(() => expect(dialog).not.toBeInTheDocument())
    expect(field).toHaveValue(text)
    expect(api.commands).toHaveLength(0)
    try {
      await user.click(screen.getByRole('button', { name: '전송' }))
      await waitFor(() => expect(api.commands).toHaveLength(1))
      if (delayed) {
        expect(pending).toHaveBeenCalledTimes(1)
        expect(acceptedOnce).not.toHaveBeenCalled()
        expect(screen.getByTestId('document-annotations')).toBeInTheDocument()
      }
    } finally {
      release.resolve()
    }
    await waitFor(() => expect(acceptedOnce).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.queryByTestId('document-annotations')).toBeNull())
    expect(field).toHaveValue('')
    expect(api.writes).toEqual([`/api/conversations/${threadId}/ag-ui/runs`])
    expect(api.commands).toHaveLength(1)
    expect(api.commands[0]).toMatchObject({ threadId, messages: [{ role: 'user', content: text }] })
    expect(api.commands[0].forwardedProps).toEqual(
      expect.objectContaining({
        moldy: expect.objectContaining({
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
        }),
      }),
    )
  },
)
