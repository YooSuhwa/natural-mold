import { QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup } from '@testing-library/react'
import { useState } from 'react'
import { afterEach, expect, it, vi } from 'vitest'
import { createTestQueryClient, render, screen, waitFor } from '../../../../tests/test-utils'
import { installChatApi, storedAnswerId, threadId } from '../../../../tests/ag-ui/ordinary-chat-api'
import { conversationKeys } from '@/lib/hooks/use-conversations'
import * as historySession from '@/lib/ag-ui/chat-history'
import '../ag-ui-runtime-section'
import { ConversationChat } from '../presets/conversation-chat'
import type { ConversationHistoryStatus } from '../moldy-chat-options'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

const unchecked = /대화를 안전하게 표시할 수 있는지/
const lentKey = /가려야 할 연결 키를 확인하지 못해.*공유받은 도구의 소유자에게/

it.each([
  ['same', 'CONVERSATION_GATE_DETECTOR_UNAVAILABLE', unchecked],
  ['changed', 'CONVERSATION_GATE_DETECTOR_UNAVAILABLE', unchecked],
  ['same', 'CONVERSATION_KEYS_UNAVAILABLE', lentKey],
] as const)(
  'restores protected history under the %s output policy after %s',
  async (policy, code, reason) => {
    installChatApi({ textOnly: true })
    const client = createTestQueryClient()
    const listKey = conversationKeys.list('synthetic-agent')
    const fixture = globalThis.fetch
    const raw = 'fixture-owner@example.test'
    const masked = '연락처 [이메일]'
    const questionId = '763d5138-a4a6-47dd-bbd9-3da1ca6f431b'
    let stage: 'original' | 'outage' | 'recovered' = 'original'
    const reads: number[] = []
    const resumeImport = Promise.withResolvers<void>()
    const createSession = historySession.createAgUiChatSession
    vi.spyOn(historySession, 'createAgUiChatSession').mockImplementation((options) => {
      const session = createSession(options)
      const refresh = session.refreshRepository
      session.refreshRepository = async (selection) => {
        const repository = await refresh(selection)
        if (stage === 'recovered') await resumeImport.promise
        return repository
      }
      return session
    })
    function Page() {
      const [history, onHistoryChange] = useState<ConversationHistoryStatus>()
      return (
        <ConversationChat
          preset="conversation"
          conversationId={threadId}
          agentId="synthetic-agent"
          readOnly={!history?.source || history.failed}
          onHistoryChange={onHistoryChange}
        />
      )
    }
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
        .pathname
      const paged = path.endsWith('/ag-ui/history-page')
      if (!paged && !path.endsWith('/ag-ui/snapshot')) return fixture(input, init)
      expect(init?.method).toBe('GET')
      if (stage === 'outage') {
        reads.push(503)
        return Response.json({ error: { code } }, { status: 503 })
      }
      reads.push(200)
      const messages = [
        { id: questionId, role: 'user', content: stage === 'original' ? raw : masked },
        { id: storedAnswerId, role: 'assistant', content: '저장된 답변입니다.' },
      ]
      const history = {
        threadId,
        protocolVersion: '1.0',
        projectionVersion: '1',
        ...(stage === 'recovered' &&
          policy === 'changed' && { outputPolicyVersion: 'a'.repeat(64) }),
        checkpointId: 'head',
        activeTipMessageId: storedAnswerId,
        messages,
        messageLinks: messages.map(({ id }, i) => ({
          messageId: id,
          uiMessageId: id,
          parentMessageId: i ? questionId : null,
        })),
        subagents: [],
        interrupts: [],
        display: {
          conversation_source: 'ui',
          total_estimated_cost: 0,
          messages: messages.map((message) => ({
            ...message,
            conversation_id: threadId,
            created_at: '2026-12-01T00:00:00Z',
          })),
        },
      }
      return Response.json(
        paged ? { history, before: null, olderCursor: null, olderTipMessageId: null } : history,
      )
    })
    render(
      <QueryClientProvider client={client}>
        <Page />
      </QueryClientProvider>,
    )
    expect(await screen.findByText(raw, {}, { timeout: 10_000 })).toBeVisible()
    expect(await screen.findByRole('textbox')).toBeEnabled()
    client.setQueryData(listKey, [{ id: threadId, title: raw }])
    stage = 'outage'
    act(() => {
      window.dispatchEvent(new Event('online'))
    })
    expect(await screen.findByText(reason)).toBeVisible()
    expect(screen.queryByRole('textbox')).toBeNull()
    expect(document.body).not.toHaveTextContent(raw)

    expect(client.getQueryData(listKey)).toEqual([{ id: threadId, title: null }])

    stage = 'recovered'
    try {
      await waitFor(() => expect(screen.getByRole('textbox')).toBeEnabled())
    } finally {
      resumeImport.resolve()
    }
    expect(reads).toContain(503)
    expect(reads.at(-1)).toBe(200)
    expect(await screen.findByText(masked)).toBeVisible()
    expect(await screen.findByText('저장된 답변입니다.')).toBeVisible()
    expect(screen.getByRole('textbox')).toBeEnabled()
    expect(document.body).not.toHaveTextContent(raw)
    expect(client.getQueryData(listKey)).toEqual(
      policy === 'same' ? [{ id: threadId, title: null }] : undefined,
    )
  },
)

it('only loads the working document after the draft conversation has been created', async () => {
  const { documentKeys } = await import('@/lib/api/document-keys')
  const client = createTestQueryClient()
  client.setQueryData(documentKeys.capabilities, {
    editor_protocol: 1,
    revisions: true,
    formats: {},
  })
  const fixture = installChatApi({ textOnly: true })
  const request = globalThis.fetch
  const reads: string[] = []
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = input instanceof Request ? input.url : String(input)
    if (url.endsWith('/ag-ui/history-page')) {
      const snapshot = await request(url.replace('/history-page', '/snapshot'), init)
      const history = {
        ...(await snapshot.json()),
        display: { conversation_source: 'ui', total_estimated_cost: 0, messages: [] },
      }
      return Response.json({ history, before: null, olderCursor: null, olderTipMessageId: null })
    }
    if (new URL(url, 'http://localhost').pathname.endsWith('/working-document')) {
      reads.push(url)
      return Response.json({ generation: 0, document: null })
    }
    return request(input, init)
  })
  const page = (draft: boolean) => (
    <QueryClientProvider client={client}>
      <ConversationChat
        preset="conversation"
        draft={draft}
        conversationId={threadId}
        agentId="synthetic-agent"
      />
    </QueryClientProvider>
  )
  const ui = render(page(true))
  await waitFor(() => expect(fixture.snapshotReads).toHaveBeenCalled())
  expect(await screen.findByRole('textbox')).toBeVisible()
  expect(reads).toHaveLength(0)
  ui.rerender(page(false))
  await waitFor(() =>
    expect(reads).toEqual([expect.stringContaining(threadId + '/working-document')]),
  )
})
