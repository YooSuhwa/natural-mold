import { act } from '@testing-library/react'
import { Suspense } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { sharesApi } from '@/lib/api/shares'
import type { Message } from '@/lib/types'
import type { SharedConversationView, TurnTrace } from '@/lib/types/share'

import { render, screen } from '../../../../../tests/test-utils'
import SharedConversationPage from '../page'

const STOPPED = '연결이 필요해 멈춘 요청이에요.'
const EMPTY = '아직 메시지가 없는 대화입니다.'
const TITLE = 'Notion 문서 정리해 줘'

function message(id: string, role: Message['role'], content: string): Message {
  return {
    id,
    conversation_id: 'c-1',
    role,
    content,
    tool_calls: null,
    tool_call_id: null,
    created_at: '2026-12-14T00:00:00Z',
  }
}

function interrupted(linked: string[], payload: Record<string, unknown>): TurnTrace {
  return {
    assistant_msg_id: linked[0],
    events: [{ id: 'e-1', method: 'input.requested', data: { interrupt_id: 'i-1', payload } }],
    last_event_id: null,
    linked_message_ids: linked,
    created_at: '2026-12-14T00:00:00Z',
    completed_at: null,
  }
}

const approval = { action_requests: [{ name: 'notion_search', args: {} }] }
const connection = {
  type: 'auth_required',
  reason: 'expired',
  items: [{ resource_name: 'Notion', credential_id: 'cred-private', connect: { kind: 'oauth' } }],
}

async function openShare(view: Partial<SharedConversationView>) {
  const fetchSpy = vi.fn()
  vi.stubGlobal('fetch', fetchSpy)
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
  vi.spyOn(sharesApi, 'getPublic').mockResolvedValue({
    share_token: 'example',
    conversation_title: TITLE,
    conversation_created_at: '2026-12-14T00:00:00Z',
    agent: { name: '리서치 도우미', description: null, image_url: null },
    messages: [],
    traces: [],
    shared_at: '2026-12-14T00:00:00Z',
    ...view,
  })
  const params = Promise.resolve({ shareId: 'example' })
  await act(async () => {
    render(
      <Suspense>
        <SharedConversationPage params={params} />
      </Suspense>,
    )
  })
  expect(await screen.findByRole('heading', { name: TITLE })).toBeVisible()
  return fetchSpy
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('public shared record of a request stopped for a connection', () => {
  it('shows the sharedRecord line when the only request is held for a connection', async () => {
    const fetchSpy = await openShare({ connection_stop_notice: true, connection_stopped: true })

    expect(screen.getByText(STOPPED)).toBeVisible()
    expect(screen.getAllByText(STOPPED)).toHaveLength(1)
    expect(screen.queryByText(EMPTY)).not.toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it.each([
    ['without a stopped request', { connection_stop_notice: true, connection_stopped: false }],
    ['with the card flag off', {}],
  ])('keeps the empty conversation %s', async (_case, flags) => {
    await openShare(flags)

    expect(screen.getByText(EMPTY)).toBeVisible()
    expect(screen.queryByText(STOPPED)).not.toBeInTheDocument()
  })

  it.each([
    ['its resume run, after an approval', approval],
    ['its first run', connection],
  ])('ends the record with the line once for a request stopped in %s', async (_case, payload) => {
    const fetchSpy = await openShare({
      connection_stop_notice: true,
      connection_stopped: true,
      messages: [
        message('u-1', 'user', TITLE),
        message('a-1', 'assistant', ''),
        message('t-1', 'tool', '[MCP Auth Error] notion_search: auth_required'),
      ],
      traces: [interrupted(['run-1', 'a-1'], payload)],
    })

    expect(screen.getAllByText(STOPPED)).toHaveLength(1)
    expect(screen.getAllByRole('listitem').at(-1)).toHaveTextContent(STOPPED)
    expect(screen.getByText(TITLE, { selector: 'p' })).toBeVisible()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    expect(document.body).not.toHaveTextContent('cred-private')
    expect(fetchSpy).not.toHaveBeenCalled()
  })
})
