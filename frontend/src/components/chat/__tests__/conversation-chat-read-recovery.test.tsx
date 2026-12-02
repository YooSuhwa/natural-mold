import { act, cleanup } from '@testing-library/react'
import { useState } from 'react'
import { afterEach, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '../../../../tests/test-utils'
import { installChatApi, storedAnswerId, threadId } from '../../../../tests/ag-ui/ordinary-chat-api'
import * as historySession from '@/lib/ag-ui/chat-history'
import { ConversationChat } from '../presets/conversation-chat'
import type { ConversationHistoryStatus } from '../moldy-chat-options'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('restores saved bubbles after a protected history read reenables the mounted conversation', async () => {
  installChatApi({ textOnly: true })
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
      // React may commit the newly authorized display (and its writable composer)
      // before the awaiting SDK lifecycle resumes to import this same repository.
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
      return Response.json(
        { error: { code: 'CONVERSATION_GATE_DETECTOR_UNAVAILABLE' } },
        { status: 503 },
      )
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
      ...(stage === 'recovered' && { outputPolicyVersion: 'a'.repeat(64) }),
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
  render(<Page />)
  expect(await screen.findByText(raw, {}, { timeout: 10_000 })).toBeVisible()
  expect(await screen.findByRole('textbox')).toBeEnabled()
  stage = 'outage'
  act(() => {
    window.dispatchEvent(new Event('online'))
  })
  expect(await screen.findByText(/대화를 안전하게 표시할 수 있는지/)).toBeVisible()
  expect(screen.queryByRole('textbox')).toBeNull()
  expect(document.body).not.toHaveTextContent(raw)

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
})
