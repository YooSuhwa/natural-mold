import { act } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import { Suspense } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { sharesApi } from '@/lib/api/shares'
import type { Message } from '@/lib/types'
import type { SharedConversationView, TurnTrace } from '@/lib/types/share'

import enMessages from '../../../../../messages/en.json'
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

async function openShare(view: Partial<SharedConversationView>, locale: 'ko' | 'en' = 'ko') {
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
    const page = (
      <Suspense>
        <SharedConversationPage params={params} />
      </Suspense>
    )
    render(
      locale === 'en' ? (
        <NextIntlClientProvider locale="en" messages={enMessages}>
          {page}
        </NextIntlClientProvider>
      ) : (
        page
      ),
    )
  })
  expect(await screen.findByRole('heading', { name: TITLE })).toBeVisible()
  const notice = locale === 'en' ? /AI generates answers/ : /AI가 답변을 작성합니다/
  expect(screen.getByText(notice)).toBeVisible()
  return fetchSpy
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
})

describe('공개 대화에서 읽을 내용', () => {
  it('설정된 문의 주소를 영어 안내와 함께 표시하고 공유한 답변을 유지한다', async () => {
    const url = 'https://help.example.test/support?source=chat'
    vi.stubEnv('NEXT_PUBLIC_MOLDY_SUPPORT_URL', '  ' + url + '  ')
    await openShare({ messages: [message('a-1', 'assistant', 'Quarterly notes')] }, 'en')
    expect(await screen.findByText('Quarterly notes', {}, { timeout: 30_000 })).toBeVisible()
    const support = screen.getByRole('link', { name: 'Contact support' })
    expect(support).toHaveAttribute('href', url)
    expect(support).toHaveAttribute('target', '_blank')
    expect(support).toHaveAttribute('rel', 'noopener noreferrer')
  })

  it('문의 주소가 없을 때도 생성 안내와 공유한 답변을 볼 수 있다', async () => {
    vi.stubEnv('NEXT_PUBLIC_MOLDY_SUPPORT_URL', undefined)
    await openShare({ messages: [message('a-1', 'assistant', '분기별 기록')] })
    expect(await screen.findByText('분기별 기록', {}, { timeout: 30_000 })).toBeVisible()
    expect(screen.queryByRole('link', { name: '문의하기' })).not.toBeInTheDocument()
  })

  it.each([
    ['메시지가 없으면', []],
    ['도구 결과만 있으면', [message('t-1', 'tool', '내부 결과 '.repeat(300))]],
  ] as const)('%s 예상 시간을 표시하지 않는다', async (_label, messages) => {
    await openShare({ messages: [...messages] })

    expect(screen.getByText(EMPTY)).toBeVisible()
    expect(screen.queryByText(/분 (읽기|이내)/)).not.toBeInTheDocument()
  })

  it('화면에 표시한 본문만으로 시간을 계산한다', async () => {
    await openShare({
      messages: [
        message('u-1', 'user', '자료를 정리해 줘'),
        message('t-1', 'tool', '내부 결과 '.repeat(300)),
        message('a-1', 'assistant', '자료를 정리했어요.'),
      ],
    })

    expect(screen.getByText('1분 이내')).toBeVisible()
    expect(screen.queryByText(/약 .*분 읽기/)).not.toBeInTheDocument()
  })

  it('긴 본문의 예상 시간을 분 단위로 올림한다', async () => {
    await openShare({ messages: [message('a-1', 'assistant', '자료 '.repeat(201))] })

    expect(screen.getByText('약 2분 읽기')).toBeVisible()
  })
})

describe('공유 대화의 영어 안내', () => {
  it('공유 상태와 이동할 곳을 알려 준다', async () => {
    await openShare({}, 'en')

    expect(screen.getByText('Shared conversation')).toBeVisible()
    expect(screen.getByText('No messages in this conversation yet.')).toBeVisible()
    expect(screen.getByRole('link', { name: /Create your own agent/ })).toHaveAttribute('href', '/')
    expect(screen.getByText('Create your own AI agent')).toBeVisible()
    expect(screen.getByRole('link', { name: /Get started with Moldy/ })).toHaveAttribute(
      'href',
      '/',
    )
    expect(screen.getByText('Shared with Moldy')).toBeVisible()
  })

  it.each([
    [0, '0 messages'],
    [1, '1 message'],
    [2, '2 messages'],
  ] as const)('메시지 %i개의 수와 읽기 시간을 표시한다', async (count, label) => {
    const messages = Array.from({ length: count }, (_, id) => message(String(id), 'user', 'Hello'))
    await openShare({ messages }, 'en')

    expect(screen.getAllByText(label)[0]).toBeVisible()
    if (count === 0) {
      expect(screen.queryByText(/min read|Less than a minute/)).not.toBeInTheDocument()
    } else {
      expect(screen.getByText('Less than a minute to read')).toBeVisible()
    }
  })
})

describe('public shared conversation', () => {
  it('tells the reader when the conversation was shared', async () => {
    await openShare({
      conversation_created_at: '2026-12-01T00:00:00Z',
      shared_at: '2026-12-29T06:10:00Z',
      messages: [message('u-1', 'user', '창고별 재고를 표로 정리해 줘')],
    })

    expect(screen.getByText('2026년 12월 29일 오후 3:10에 공유한 대화')).toBeVisible()
  })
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
