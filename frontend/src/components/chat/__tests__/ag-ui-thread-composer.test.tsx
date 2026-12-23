import { AssistantRuntimeProvider, useAuiState } from '@assistant-ui/react'
import { useAgUiRuntime } from '@assistant-ui/react-ag-ui'
import { act, fireEvent } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { createQueueDraftState } from '@/lib/ag-ui/chat-queue-draft'
import { AgUiChatActionContext, type AgUiChatActions } from '@/lib/ag-ui/chat-action-context'
import { agUiAttachmentAdapter } from '@/lib/ag-ui/chat-attachment-adapter'
import {
  MainConversation,
  createHandoverDraft,
  type MainBinding,
} from '@/lib/ag-ui/main-conversation'
import { webComposerContext } from '@/lib/ag-ui/web-command-id'
import * as uploads from '@/lib/api/uploads'
import { moldyAttachmentAdapter } from '@/lib/chat/attachment-adapter'
import * as clientLogger from '@/lib/logging/client-logger'
import { conversationId, createFixtureAgent } from '../../../../tests/ag-ui/chat-ui-fixtures'
import { server } from '../../../../tests/setup'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import type { ResourceContextReference } from '@/lib/chat/context/resource-context'
import { DocumentRetries } from '../context/document-retry'
import { ThreadComposer } from '../assistant-thread-composer'
import { ChatConversationContext } from '../conversation-context'

const uploadId = '25976b8a-4046-47a3-b95f-7e17063b1803'
const file = new File(['private attachment bytes'], 'invoice.txt', { type: 'text/plain' })
const uploaded = {
  id: uploadId,
  filename: file.name,
  mime_type: file.type,
  size_bytes: file.size,
  url: '/uploads/invoice',
  created_at: '2026-11-27T00:00:00Z',
}

function setupComposer(
  shouldQueue: boolean,
  retries: readonly ResourceContextReference[] = [],
  main = false,
  recoveredDraft?: { text: string; clear: () => void },
  showContextGauge = false,
) {
  const { agent, fetch } = createFixtureAgent(() => [])
  const actions = {
    shouldQueue,
    canStopActiveRun: shouldQueue,
    attachmentAdapter: agUiAttachmentAdapter(moldyAttachmentAdapter),
    outputPolicyVersion: null as string | null,
    queueDraftState: createQueueDraftState(),
    queueDraft: vi.fn<AgUiChatActions['queueDraft']>().mockResolvedValue(undefined),
    stopActiveRun: vi.fn<AgUiChatActions['stopActiveRun']>().mockResolvedValue(undefined),
    getBranchRunConfig: vi.fn<AgUiChatActions['getBranchRunConfig']>(),
  }
  let historyPending = false
  function ActiveComposer() {
    const isRunning = useAuiState((state) => state.thread.isRunning)
    return (
      <AgUiChatActionContext.Provider
        value={{ ...actions, historyPending, shouldQueue: shouldQueue || isRunning }}
      >
        <DocumentRetries value={retries}>
          <ThreadComposer
            enableAttachments
            enableMessageQueue
            enableRunSteer
            showContextGauge={showContextGauge}
          />
        </DocumentRetries>
      </AgUiChatActionContext.Provider>
    )
  }
  let paused = false
  function Chat({ binding }: { binding?: MainBinding }) {
    const runtime = useAgUiRuntime({
      agent,
      isSendDisabled: historyPending,
      getRunContext: webComposerContext,
      adapters: { attachments: actions.attachmentAdapter },
    })
    if (paused) return null
    return (
      <AssistantRuntimeProvider runtime={runtime}>
        <ChatConversationContext.Provider value={binding?.executionId ?? conversationId}>
          <MainConversation.Provider
            value={
              binding ??
              (main
                ? {
                    main: {
                      main_conversation_id: conversationId,
                      main_generation: 0,
                      context_revision: 1,
                      checkpoint_id: null,
                    },
                    executionId: conversationId,
                    inlineChoices: true,
                    recoveredDraft,
                    actions: [],
                    refresh: async () => {},
                  }
                : null)
            }
          >
            <ActiveComposer />
          </MainConversation.Provider>
        </ChatConversationContext.Provider>
      </AssistantRuntimeProvider>
    )
  }
  const view = render(<Chat />)
  return {
    ...view,
    user: userEvent.setup(),
    actions,
    fetch,
    setHistoryPending: (pending: boolean) => {
      historyPending = pending
      view.rerender(<Chat />)
    },
    pause: (value: boolean) => {
      paused = value
      view.rerender(<Chat />)
    },
    restore: (draft: NonNullable<typeof recoveredDraft>) => {
      recoveredDraft = draft
      view.rerender(<Chat />)
    },
    bind: (binding: MainBinding) =>
      view.rerender(<Chat key={binding.executionId} binding={binding} />),
  }
}

async function pasteAttachment() {
  fireEvent.paste(screen.getByRole('textbox'), { clipboardData: { files: [file] } })
  expect(await screen.findByText(file.name)).toBeVisible()
}

beforeEach(() => {
  server.use(
    http.get('*/api/artifacts', () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get('*/api/conversations/:id/files', () => HttpResponse.json([])),
    http.post('*/api/conversations/:id/followup-suggestion', () =>
      HttpResponse.json({ suggestion: null }),
    ),
  )
})
afterEach(() => vi.restoreAllMocks())

describe('normal AG-UI chat composer', () => {
  it.each(['Enter', 'submit'])(
    'keeps an early %s visible until a manual retry after history loads',
    async (method) => {
      const { fetch, user, actions, setHistoryPending } = setupComposer(false)
      setHistoryPending(true)
      const input = screen.getByRole('textbox')
      await user.type(input, '내일 일정')
      if (method === 'Enter') await user.keyboard('{Enter}')
      else act(() => input.closest('form')?.requestSubmit())
      expect(input).toHaveValue('내일 일정')
      expect(input).toHaveFocus()
      expect(screen.getByText('대화를 불러오는 중이라 아직 보내지 않았어요.')).toBeVisible()
      setHistoryPending(false)
      expect(
        await screen.findByText('대화를 불러왔어요. 입력한 내용을 확인하고 다시 보내 주세요.'),
      ).toBeVisible()
      expect(input).toHaveValue('내일 일정')
      expect(fetch).not.toHaveBeenCalled()
      expect(actions.queueDraft).not.toHaveBeenCalled()
      await user.keyboard('{Enter}')
      await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1))
      expect(
        screen.queryByText('대화를 불러왔어요. 입력한 내용을 확인하고 다시 보내 주세요.'),
      ).not.toBeInTheDocument()
      expect(actions.queueDraft).not.toHaveBeenCalled()
    },
  )

  it('clears the loading notice when a main conversation draft is edited', async () => {
    const { user, fetch, actions, setHistoryPending } = setupComposer(false, [], true)
    setHistoryPending(true)
    const input = screen.getByRole('textbox')
    await user.type(input, '원래 질문{Enter}')
    expect(screen.getByText('대화를 불러오는 중이라 아직 보내지 않았어요.')).toBeVisible()
    await user.keyboard('에 추가')
    setHistoryPending(false)
    expect(input).toHaveValue('원래 질문에 추가')
    expect(
      screen.queryByText('대화를 불러왔어요. 입력한 내용을 확인하고 다시 보내 주세요.'),
    ).not.toBeInTheDocument()
    expect(fetch).not.toHaveBeenCalled()
    expect(actions.queueDraft).not.toHaveBeenCalled()
  })

  it('never asks the user to resend a draft that was only typed during history loading', async () => {
    const { fetch, user, setHistoryPending } = setupComposer(false)
    setHistoryPending(true)
    await user.type(screen.getByRole('textbox'), '입력만')
    setHistoryPending(false)
    expect(
      screen.queryByText('대화를 불러왔어요. 입력한 내용을 확인하고 다시 보내 주세요.'),
    ).not.toBeInTheDocument()
    expect(fetch).not.toHaveBeenCalled()
  })

  it('uses only the active authorized main model to show the context limit', () => {
    const { bind } = setupComposer(false, [], true, undefined, true)
    const current: MainBinding = {
      executionId: conversationId,
      main: {
        main_conversation_id: conversationId,
        main_generation: 1,
        context_revision: 1,
        checkpoint_id: null,
      },
      actions: [],
      refresh: vi.fn(),
      model: { display_name: 'Garden', context_window: 128000 },
    }
    bind(current)
    expect(screen.getByText('Garden').parentElement).toHaveTextContent('128K')
    bind({ ...current, model: { display_name: 'Tulip' } })
    expect(screen.getByText('Tulip').parentElement).toHaveTextContent('미설정')
    expect(screen.queryByText('Garden')).toBeNull()
    bind({ ...current, model: undefined })
    expect(screen.queryByText('Tulip')).toBeNull()
    expect(screen.queryByText(/128K/)).toBeNull()
  })

  it('restores only the unconfirmed question without sending or enqueuing it', async () => {
    const recovery = { text: '직접 확인할 내용', clear: vi.fn() }
    const { fetch, actions } = setupComposer(false, [], true, recovery)
    await waitFor(() => expect(screen.getByRole('textbox')).toHaveValue(recovery.text))
    expect(recovery.clear).toHaveBeenCalledTimes(1)
    expect(actions.queueDraft).not.toHaveBeenCalled()
    expect(fetch).not.toHaveBeenCalled()
  })

  it.each(['앞에 추가', '버리기'])(
    'waits for %s when the user has already typed another question',
    async (choice) => {
      const recovery = { text: '이전 문장', clear: vi.fn() }
      const { user, fetch, actions, restore } = setupComposer(false, [], true)
      const input = screen.getByRole('textbox')
      await user.type(input, '다음 문장')
      restore(recovery)
      expect(input).toHaveValue('다음 문장')
      expect(recovery.clear).not.toHaveBeenCalled()
      await user.click(await screen.findByRole('button', { name: choice }))
      expect(input).toHaveValue(choice === '앞에 추가' ? '이전 문장\n다음 문장' : '다음 문장')
      expect(recovery.clear).toHaveBeenCalledTimes(1)
      expect(fetch).not.toHaveBeenCalled()
      expect(actions.queueDraft).not.toHaveBeenCalled()
    },
  )

  it('allocates one public identity for an ordinary turn even before a policy is known', async () => {
    const { user, fetch } = setupComposer(false)
    await user.type(screen.getByRole('textbox'), 'hello{Enter}')
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1))
    const command = JSON.parse(String(fetch.mock.calls[0][1]?.body))
    expect(command.runId).toMatch(/^moldy-[bcdfghjklmnpqrtv]{32}$/)
    expect(command.messages).toEqual([{ role: 'user', id: command.runId, content: 'hello' }])
    expect(command.context).toEqual([])
  })

  it('sends a file-only draft through the official runtime using the confirmed upload ID', async () => {
    const upload = vi.spyOn(uploads, 'uploadFile').mockResolvedValue(uploaded)
    const { user, fetch, actions } = setupComposer(false)
    await pasteAttachment()
    expect(upload).not.toHaveBeenCalled()

    await user.click(screen.getByRole('button', { name: '전송' }))
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1))
    const body = String(fetch.mock.calls[0][1]?.body)
    expect(JSON.parse(body)).toMatchObject({
      threadId: conversationId,
      messages: [
        {
          role: 'user',
          content: [
            {
              type: 'document',
              source: {
                type: 'file',
                value: uploadId,
                mimeType: file.type,
                provider: 'moldy',
              },
            },
          ],
        },
      ],
      forwardedProps: { moldy: { attachmentIds: [uploadId] } },
    })
    expect(body).not.toMatch(/local-|private attachment bytes|\/uploads\/invoice/)
    expect(upload).toHaveBeenCalledTimes(1)
    expect(actions.queueDraft).not.toHaveBeenCalled()
  })

  it.each(['Enter', 'form submit'])(
    'queues %s once and preserves edits during acknowledgement',
    async (entry) => {
      const { user, actions, fetch } = setupComposer(true)
      const receipt = Promise.withResolvers<void>()
      actions.queueDraft.mockReturnValueOnce(receipt.promise)
      const input = screen.getByRole('textbox')
      await user.type(input, 'queue this')
      if (entry === 'Enter') {
        await user.keyboard('{Enter}')
      } else {
        act(() => input.closest('form')?.requestSubmit())
      }
      await waitFor(() => expect(actions.queueDraft).toHaveBeenCalledTimes(1))
      expect(actions.queueDraft).toHaveBeenCalledWith(
        expect.objectContaining({
          role: 'user',
          content: [{ type: 'text', text: 'queue this' }],
        }),
        false,
      )
      expect(input).toHaveValue('queue this')
      await user.type(input, ' plus a later edit{Enter}')
      await act(async () => receipt.resolve())
      expect(input).toHaveValue('queue this plus a later edit')
      expect(actions.queueDraft).toHaveBeenCalledTimes(1)
      expect(fetch).not.toHaveBeenCalled()
    },
  )

  it.each([
    'before receipt',
    'after receipt',
    'new draft',
    'unconfirmed',
    'new policy',
    'new attachment',
    'double send',
  ])('reconciles only the submitted draft when history is reloaded %s', async (when) => {
    const { actions, pause, user, fetch } = setupComposer(true)
    const receipt = Promise.withResolvers<void>()
    actions.queueDraft.mockReturnValueOnce(receipt.promise)
    await user.type(screen.getByRole('textbox'), 'queued{Enter}')
    await waitFor(() => expect(actions.queueDraft).toHaveBeenCalledTimes(1))
    pause(true)
    expect(screen.queryByRole('textbox')).toBeNull()
    if (when === 'new policy') actions.outputPolicyVersion = 'replacement'
    if (when !== 'after receipt') {
      pause(false)
      const input = screen.getByRole('textbox')
      expect(input).toHaveValue('queued')
      if (when === 'new draft') await user.type(input, ' and edited')
      if (when === 'new attachment') await pasteAttachment()
      if (when === 'double send') await user.type(input, '{Enter}')
    }
    await act(async () => {
      if (when === 'unconfirmed') receipt.reject(new Error('missing receipt'))
      else receipt.resolve()
    })
    if (when === 'after receipt') pause(false)
    const expected =
      when === 'new draft'
        ? 'queued and edited'
        : ['unconfirmed', 'new policy', 'new attachment'].includes(when)
          ? 'queued'
          : ''
    if (when === 'new attachment') expect(screen.getByText(file.name)).toBeVisible()
    await waitFor(() => expect(screen.getByRole('textbox')).toHaveValue(expected))
    expect(actions.queueDraft).toHaveBeenCalledTimes(1)
    expect(fetch).not.toHaveBeenCalled()
  })

  it('keeps queued input on the server when the active official runtime finishes', async () => {
    const { user, actions, fetch } = setupComposer(false)
    const respond = fetch.getMockImplementation()
    if (!respond) throw new Error('A fixture response is required')
    const hold = Promise.withResolvers<void>()
    fetch.mockImplementationOnce(async (...args) => {
      await hold.promise
      return respond(...args)
    })
    const input = screen.getByRole('textbox')
    await user.type(input, 'first request{Enter}')
    await waitFor(() => expect(fetch).toHaveBeenCalledOnce())
    expect(await screen.findByRole('button', { name: '다음 요청으로 대기' })).toBeVisible()
    await user.type(input, 'second request{Enter}')
    await waitFor(() => expect(actions.queueDraft).toHaveBeenCalledOnce())
    await act(async () => hold.resolve())
    expect(await screen.findByRole('button', { name: '전송' })).toBeVisible()
    expect(input).toHaveValue('')
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('keeps a rejected file-only draft and reuses its upload on the confirmed interrupt', async () => {
    const upload = vi.spyOn(uploads, 'uploadFile').mockResolvedValue(uploaded)
    const warning = vi.spyOn(clientLogger, 'reportClientWarning').mockImplementation(() => {})
    const { user, actions, fetch } = setupComposer(true)
    actions.queueDraft
      .mockRejectedValueOnce(new Error('unconfirmed receipt'))
      .mockRejectedValueOnce(new Error('still unconfirmed'))
    await pasteAttachment()
    await user.click(screen.getByRole('button', { name: '다음 요청으로 대기' }))
    await waitFor(() => expect(actions.queueDraft).toHaveBeenCalledTimes(1))
    const retry = () => screen.getByRole('button', { name: '지금 반영' })
    await waitFor(() => expect(retry()).toBeEnabled())
    expect(warning).toHaveBeenCalledTimes(1)
    expect(screen.getByText(file.name)).toBeVisible()
    await user.click(screen.getByRole('button', { name: '다음 요청으로 대기' }))
    await waitFor(() => expect(warning).toHaveBeenCalledTimes(2))
    const [first, second] = actions.queueDraft.mock.calls
    expect(second[0]).toBe(first[0])
    await user.click(retry())
    await user.click(screen.getByRole('button', { name: '지금 반영 취소' }))
    expect(actions.queueDraft).toHaveBeenCalledTimes(2)
    await user.click(retry())
    await user.click(screen.getByRole('button', { name: '중단하고 새로 시작' }))
    await waitFor(() => expect(screen.queryByText(file.name)).not.toBeInTheDocument())
    expect(
      actions.queueDraft.mock.calls.map(([draft, interrupt]) => ({
        ids: draft.attachments?.map((attachment) => attachment.id),
        interrupt,
      })),
    ).toEqual([
      { ids: [uploadId], interrupt: false },
      { ids: [uploadId], interrupt: false },
      { ids: [uploadId], interrupt: true },
    ])
    expect(upload).toHaveBeenCalledTimes(1)
    expect(fetch).not.toHaveBeenCalled()
  })

  it('drops a removed selection before its upload finishes without queuing an empty message', async () => {
    const pending = Promise.withResolvers<typeof uploaded>()
    const upload = vi.spyOn(uploads, 'uploadFile').mockReturnValue(pending.promise)
    const { user, actions, fetch } = setupComposer(true)
    await pasteAttachment()
    await user.click(screen.getByRole('button', { name: '다음 요청으로 대기' }))
    await waitFor(() => expect(upload).toHaveBeenCalledOnce())
    await user.click(screen.getByRole('button', { name: '첨부 파일 제거' }))
    await act(async () => pending.resolve(uploaded))
    expect(actions.queueDraft).not.toHaveBeenCalled()
    expect(fetch).not.toHaveBeenCalled()
    expect(screen.queryByText(file.name)).not.toBeInTheDocument()
  })

  it('waits for the server to identify the run before exposing Stop', async () => {
    const { user, fetch, actions } = setupComposer(false)
    const begin = fetch.getMockImplementation()
    if (!begin) throw new Error('Missing test transport')
    const release = Promise.withResolvers<void>()
    fetch.mockImplementationOnce(async (...args) => {
      await release.promise
      return begin(...args)
    })
    await user.type(screen.getByRole('textbox'), 'wait for receipt{Enter}')
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole('button', { name: '중단' })).not.toBeInTheDocument()
    await act(async () => {
      release.resolve()
    })
    expect(actions.stopActiveRun).not.toHaveBeenCalled()
  })

  it.each(['/stop', '   /stop', '/search report', '@reader', '/files'])(
    'preserves pasted content as one message without dispatching %s',
    async (value) => {
      const { user, actions } = setupComposer(true)
      const box = screen.getByRole('textbox')
      await user.click(box)
      await user.paste(value)
      await user.keyboard('{Enter}')
      expect(actions.stopActiveRun).not.toHaveBeenCalled()
      await waitFor(() => expect(actions.queueDraft).toHaveBeenCalledTimes(1))
      expect(actions.queueDraft).toHaveBeenCalledWith(
        expect.objectContaining({ role: 'user', content: [{ type: 'text', text: value }] }),
        false,
      )
    },
  )

  it.each([
    '/var/stop',
    '내역 `명령 /stop',
    '지금 /stop',
    'person@example.org',
    'https://example.org/stop',
    '여기는 /stop 입니다',
  ])('keeps command-like prose in a message: %s', async (value) => {
    const { user, actions } = setupComposer(true)
    const box = screen.getByRole('textbox')
    await user.type(box, value)
    await user.keyboard('{Enter}')
    expect(actions.stopActiveRun).not.toHaveBeenCalled()
    await waitFor(() => expect(actions.queueDraft).toHaveBeenCalledTimes(1))
    expect(actions.queueDraft).toHaveBeenCalledWith(
      expect.objectContaining({ role: 'user', content: [{ type: 'text', text: value }] }),
      false,
    )
  })

  it.each(['/st', '/unknown 보고서'])(
    'preserves an unknown command until a plain text send is chosen: %s',
    async (value) => {
      const { user, actions } = setupComposer(true)
      const box = screen.getByRole('textbox')
      await user.type(box, value)
      await user.keyboard('{Enter}')
      expect(actions.stopActiveRun).not.toHaveBeenCalled()
      expect(actions.queueDraft).not.toHaveBeenCalled()
      expect(box).toHaveValue(value)
      await user.click(await screen.findByRole('button', { name: '일반 글로 보내기' }))
      await waitFor(() => expect(actions.queueDraft).toHaveBeenCalledTimes(1))
      expect(actions.queueDraft).toHaveBeenCalledWith(
        expect.objectContaining({ content: [{ type: 'text', text: value }] }),
        false,
      )
    },
  )

  it('rejects an unexpected stop argument and the IME confirmation key without sending', async () => {
    const { user, actions } = setupComposer(true)
    const box = screen.getByRole('textbox')
    await user.type(box, '/stop')
    fireEvent.keyDown(box, { key: 'Enter', keyCode: 229 })
    fireEvent.compositionStart(box)
    fireEvent.keyDown(box, { key: 'Enter' })
    fireEvent.compositionEnd(box)
    await user.type(box, ' extra{Enter}')
    expect(box).toHaveValue('/stop extra')
    expect(actions.stopActiveRun).not.toHaveBeenCalled()
    expect(actions.queueDraft).not.toHaveBeenCalled()
  })

  it('keeps an attached stop command as a draft', async () => {
    vi.spyOn(uploads, 'uploadFile').mockResolvedValue(uploaded)
    const { user, actions } = setupComposer(true)
    await pasteAttachment()
    const box = screen.getByRole('textbox')
    await user.type(box, '/stop{Enter}')
    expect(actions.stopActiveRun).not.toHaveBeenCalled()
    await waitFor(() => expect(actions.queueDraft).toHaveBeenCalledTimes(1))
    expect(actions.queueDraft).toHaveBeenCalledWith(
      expect.objectContaining({
        attachments: [expect.objectContaining({ id: uploadId })],
        content: [{ type: 'text', text: '/stop' }],
      }),
      false,
    )
  })

  it('dispatches a typed stop from the queue button once', async () => {
    const { user, actions } = setupComposer(true)
    await user.type(screen.getByRole('textbox'), '/stop')
    await user.click(screen.getByRole('button', { name: '다음 요청으로 대기' }))
    await waitFor(() => expect(actions.stopActiveRun).toHaveBeenCalledTimes(1))
    expect(actions.queueDraft).not.toHaveBeenCalled()
  })

  it('uses the normal send button to offer text for an unknown command and keeps the original', async () => {
    const { user, fetch } = setupComposer(false)
    await user.type(screen.getByRole('textbox'), '/missing abc')
    await user.click(screen.getByRole('button', { name: '전송' }))
    expect(fetch).not.toHaveBeenCalled()
    await user.click(await screen.findByRole('button', { name: '일반 글로 보내기' }))
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1))
    expect(JSON.parse(String(fetch.mock.calls[0][1]?.body)).messages[0].content).toBe(
      '/missing abc',
    )
  })

  it('keeps a pasted stop literal while editing and accepts a newly typed command after clearing', async () => {
    const { user, actions } = setupComposer(true)
    const box = screen.getByRole('textbox')
    await user.click(box)
    await user.paste('/sto')
    await user.keyboard('p{Enter}')
    await waitFor(() => expect(actions.queueDraft).toHaveBeenCalledTimes(1))
    expect(actions.stopActiveRun).not.toHaveBeenCalled()
    await user.clear(box)
    await user.type(box, '/stop{Enter}')
    await waitFor(() => expect(actions.stopActiveRun).toHaveBeenCalledTimes(1))
  })

  it.each([true, false])(
    'replaces one selection, preserves the draft and attachment and sends only the chosen block (remove=%s)',
    async (remove) => {
      vi.spyOn(uploads, 'uploadFile').mockResolvedValue(uploaded)
      const id = crypto.randomUUID()
      const reference = (letter: string): ResourceContextReference => ({
        kind: 'file',
        id,
        label: '격리자료.pdf',
        document_selection: {
          job_id: crypto.randomUUID(),
          run_id: crypto.randomUUID(),
          revision: 1,
          blocks: [letter.repeat(64)],
        },
      })
      const a = reference('a')
      const b = reference('b')
      const { user, actions } = setupComposer(true, [a, b])
      const input = screen.getByRole('textbox')
      expect(screen.getByRole('button', { name: /구간 2\/2/ })).toBeVisible()
      await user.click(screen.getAllByRole('button', { name: /읽힌 범위만 사용.*격리자료/ })[0])
      await waitFor(() => expect(input).toHaveFocus())
      fireEvent.compositionStart(input)
      fireEvent.change(input, { target: { value: '구간 검토' } })
      fireEvent.keyDown(input, { key: 'Enter', isComposing: true })
      expect(actions.queueDraft).not.toHaveBeenCalled()
      fireEvent.compositionEnd(input, { data: '구간 검토' })
      await pasteAttachment()
      await user.click(screen.getByRole('button', { name: /선택 구간 바꾸기.*격리자료/ }))
      await waitFor(() => expect(input).toHaveFocus())
      expect(input).toHaveValue('구간 검토')
      expect(screen.getByText('선택한 구간 2/2')).toBeVisible()
      expect(screen.getAllByRole('button', { name: '격리자료.pdf 제거' })).toHaveLength(1)
      if (remove) await user.click(screen.getByRole('button', { name: '격리자료.pdf 제거' }))
      await user.click(screen.getByRole('button', { name: '다음 요청으로 대기' }))
      await waitFor(() => expect(actions.queueDraft).toHaveBeenCalledTimes(1))
      const [message] = actions.queueDraft.mock.calls[0]
      expect(message.runConfig?.custom?.resource_context).toEqual(remove ? undefined : [b])
      expect(message.attachments?.map((item) => item.id)).toEqual([uploadId])
      expect(message.content).toEqual([{ type: 'text', text: '구간 검토' }])
      expect(JSON.stringify(message)).not.toContain('a'.repeat(64))
      if (remove) expect(JSON.stringify(message)).not.toContain('b'.repeat(64))
    },
  )

  it.each(['stop button', '/stop'])('sends one explicit server stop using %s', async (entry) => {
    const { user, actions, fetch, unmount } = setupComposer(true)
    expect(actions.stopActiveRun).not.toHaveBeenCalled()
    if (entry === '/stop') {
      await user.type(screen.getByRole('textbox'), '/stop{Enter}')
    } else {
      await user.click(screen.getByRole('button', { name: '중단' }))
    }
    unmount()
    expect(actions.stopActiveRun).toHaveBeenCalledTimes(1)
    expect(actions.queueDraft).not.toHaveBeenCalled()
    expect(fetch).not.toHaveBeenCalled()
  })
})
it('dismisses the main mention menu without losing the Korean query', async () => {
  server.use(
    http.post('*/api/moldy/candidates/search', () =>
      HttpResponse.json({
        items: [
          {
            kind: 'agent',
            label: '날씨 도우미',
            id: uploadId,
            allowed_intents: ['view'],
            availability: 'available',
            revision: 'v2',
          },
        ],
        next_cursor: null,
      }),
    ),
  )
  const { user, fetch } = setupComposer(false, [], true)
  const input = screen.getByRole('textbox')
  await user.type(input, '질문 @날')
  expect(await screen.findByRole('option', { name: /날씨 도우미/ })).toBeVisible()
  await user.keyboard('{Escape}')
  await waitFor(() => expect(screen.queryByRole('option', { name: /날씨 도우미/ })).toBeNull())
  expect(input).toHaveValue('질문 @날')
  expect(fetch).not.toHaveBeenCalled()
})

it.each(['successor', 'generation', 'different', 'branch'])(
  'keeps unsent main text only for an immediate %s handover',
  async (mode) => {
    const { user, bind, fetch, actions } = setupComposer(false)
    const current: MainBinding = {
      executionId: conversationId,
      main: {
        main_conversation_id: conversationId,
        main_generation: 2,
        context_revision: 4,
        checkpoint_id: null,
      },
      actions: [],
      refresh: vi.fn(),
      handoverDraft: createHandoverDraft(),
    }
    bind(current)
    await user.type(screen.getByRole('textbox'), '이어서')
    bind({ ...current, handoverRequired: true })
    expect(screen.queryByRole('button', { name: '전송' })).toBeNull()
    expect(screen.getByRole('textbox')).toHaveValue('이어서')
    await user.type(screen.getByRole('textbox'), '{Enter}질문')
    expect(fetch).not.toHaveBeenCalled()
    expect(actions.queueDraft).not.toHaveBeenCalled()
    const next = {
      ...current,
      executionId: crypto.randomUUID(),
      main: {
        ...current.main,
        context_revision: 5,
        main_generation: mode === 'generation' ? 3 : 2,
        main_conversation_id: mode === 'different' ? crypto.randomUUID() : conversationId,
        checkpoint_id: mode === 'branch' ? 'fork' : null,
      },
    }
    bind(next)
    await waitFor(() =>
      expect(screen.getByRole('textbox')).toHaveValue(mode === 'successor' ? '이어서\n질문' : ''),
    )
    expect(fetch).not.toHaveBeenCalled()
    expect(actions.queueDraft).not.toHaveBeenCalled()
    if (mode === 'successor') {
      await user.click(screen.getByRole('button', { name: '전송' }))
      await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1))
      expect(JSON.parse(String(fetch.mock.calls[0][1]?.body)).messages[0].content).toBe(
        '이어서\n질문',
      )
    }
  },
)
