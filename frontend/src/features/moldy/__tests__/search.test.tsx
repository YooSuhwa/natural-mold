import { useRef, useState } from 'react'
import { MainConversation } from '@/lib/ag-ui/main-conversation'
import { useInlineChoices } from '@/components/chat/context/inline-choices'
import { expect, it, vi } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import {
  createTestQueryClient,
  render,
  screen,
  userEvent,
  waitFor,
} from '../../../../tests/test-utils'
import * as client from '@/lib/api/client'
import { act } from '@testing-library/react'
import { ApiError } from '@/lib/api/errors'
import { announceLinkRequired } from '@/lib/ag-ui/moldy-link-required'
import { Directory, SearchSheet } from '../search'

vi.mock('@/lib/hooks/use-my-usage', () => ({ useMyUsageBudget: () => ({}) }))
vi.mock('@/components/usage/member-budget', () => ({ MemberBudget: () => null }))

it('links a matched private title to its agent, then drops it on a failed search without losing the question', async () => {
  const user = userEvent.setup()
  const evidence = crypto.randomUUID()
  const id = crypto.randomUUID()
  const url = '/agents/' + id
  const api = vi
    .spyOn(client, 'apiFetch')
    .mockResolvedValueOnce({
      items: [
        {
          kind: 'agent',
          id,
          label: '리서처',
          subtitle: '업무',
          allowed_intents: ['view'],
          revision: '1',
          url,
          evidence_ref: evidence,
        },
      ],
      next_cursor: null,
    })
    .mockRejectedValue(new Error('offline'))
  try {
    render(<Directory orgId="org" owner="user" conversation="chat" />)
    expect(await screen.findByRole('link', { name: '검색어가 포함된 대화 보기' })).toHaveAttribute(
      'href',
      url + '/conversations/' + evidence,
    )
    const search = screen.getByRole('searchbox')
    await user.type(search, 'Fleet')
    expect(screen.queryByRole('link', { name: '검색어가 포함된 대화 보기' })).toBeNull()
    await screen.findByRole('button', { name: /다시 시도/ })
    expect(search).toHaveValue('Fleet')
    expect(screen.queryByRole('link', { name: '검색어가 포함된 대화 보기' })).toBeNull()
    expect(api.mock.calls.every(([path]) => path === '/api/moldy/candidates/search')).toBe(true)
  } finally {
    api.mockRestore()
  }
})

it('opens only a current, explicitly requested tool review, without replaying the message', async () => {
  const user = userEvent.setup()
  const main = {
    main_conversation_id: crypto.randomUUID(),
    main_generation: 1,
    context_revision: 3,
    checkpoint_id: null,
  }
  const cid = main.main_conversation_id
  const id = crypto.randomUUID()
  const refs = {
    version: 1,
    bindings: [{ key: 'a', kind: 'mcp_tool', id, revision: '1' }],
    segments: [{ text: '오늘 ' }, { ref: 'a', display: '/도구' }],
  }
  const api = vi.spyOn(client, 'apiFetch').mockResolvedValue({
    confirmation_id: crypto.randomUUID(),
    name: '도구',
    version: '1',
    source: '일정',
    state: 'connect',
  })
  const error = new ApiError(409, 'MOLDY_LINK_REQUIRED', '', { position: 1 })
  try {
    render(<SearchSheet orgId="org" owner="user" conversation={cid} main={main} />)
    act(() => {
      announceLinkRequired(error, { ...main, context_revision: 2 }, cid, refs)
      announceLinkRequired(error, main, crypto.randomUUID(), refs)
      announceLinkRequired(
        new ApiError(409, 'MOLDY_LINK_REQUIRED', '', { position: 0 }),
        main,
        cid,
        refs,
      )
    })
    expect(screen.queryByRole('dialog')).toBeNull()
    act(() => announceLinkRequired(error, main, cid, refs))
    expect(await screen.findByRole('dialog')).toHaveTextContent('아직 요청을 보내지 않았어요')
    expect(api).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: '연결 상태 확인' }))
    expect(await screen.findByRole('button', { name: '몰디에 연결' })).toBeVisible()
    expect(api).toHaveBeenCalledTimes(1)
    expect(api.mock.calls[0][0]).toBe('/api/moldy/links')
    expect(JSON.parse(String(api.mock.calls[0][1]?.body))).toMatchObject({
      operation: 'review',
      target_id: id,
      revision: '1',
      main,
    })
  } finally {
    api.mockRestore()
  }
})

function Draft({ scope }: { scope: string }) {
  const input = useRef<HTMLTextAreaElement>(null)
  const [text, write] = useState('')
  const choices = useInlineChoices({ scope, text, input, write, onRefs: () => {} })
  return (
    <>
      <textarea
        aria-label="메시지"
        ref={input}
        value={text}
        onChange={(event) => write(event.target.value)}
      />
      {choices.panel}
    </>
  )
}

it.each(['inline', 'directory'])(
  'pins both versions and confirms only the named agent (%s)',
  async (path) => {
    const user = userEvent.setup()
    const cid = crypto.randomUUID()
    const main = {
      main_conversation_id: cid,
      main_generation: 2,
      context_revision: 4,
      checkpoint_id: null,
    }
    const agent = {
      kind: 'agent',
      label: '기술 리서처',
      id: crypto.randomUUID(),
      revision: '7',
      allowed_intents: ['view', 'review_link'],
      url: '/agents',
    }
    const skill = {
      kind: 'skill',
      label: '보고서 작성',
      id: crypto.randomUUID(),
      revision: '8',
      allowed_intents: ['view', 'review_link'],
      url: '/skills',
    }
    const decisions: unknown[] = []
    const api = vi.spyOn(client, 'apiFetch').mockImplementation(async (url, opts) => {
      const data = JSON.parse(String(opts?.body))
      if (url === '/api/moldy/candidates/search')
        return {
          items: [data.trigger === '/' || data.kinds?.[0] === 'skill' ? skill : agent],
          next_cursor: null,
        }
      expect(url).toBe('/api/moldy/links')
      decisions.push(data)
      return {
        confirmation_id: 'frozen',
        agent_id: agent.id,
        agent_name: agent.label,
        name: skill.label,
        version: skill.revision,
        state: data.operation === 'review' ? 'connect' : 'connected',
      }
    })
    try {
      const sheet = <SearchSheet conversation={cid} main={main} owner="me" orgId="org" />
      if (path === 'inline') {
        render(
          <MainConversation
            value={{
              executionId: cid,
              main,
              inlineChoices: true,
              actions: [],
              refresh: async () => null,
            }}
          >
            <Draft scope={cid} />
            {sheet}
          </MainConversation>,
        )
        const input = screen.getByRole('textbox')
        await user.type(input, '@기술')
        await screen.findByText(agent.id.slice(0, 6), { exact: false })
        await user.keyboard('{Enter}/보고')
        await screen.findByText(skill.id.slice(0, 6), { exact: false })
        await user.keyboard('{Enter}')
        expect(input).toHaveValue('@기술 리서처 /보고서 작성 ')
      } else {
        render(<Directory conversation={cid} main={main} owner="me" orgId="org" />)
      }
      await user.click(await screen.findByRole('button', { name: '담당자 스킬 관리' }))
      if (path === 'inline')
        expect(await screen.findByRole('dialog')).toHaveTextContent(
          '작성 중인 메시지는 전송하지 않아요',
        )
      expect(decisions).toHaveLength(0)
      await user.click(await screen.findByRole('button', { name: '연결 상태 확인' }))
      expect(await screen.findByText(/기술 리서처.*보고서 작성 스킬/)).toBeVisible()
      expect(decisions).toHaveLength(1)
      const pair = {
        main,
        conversation_id: cid,
        target_id: skill.id,
        kind: 'skill',
        revision: '8',
        recipient: { id: agent.id, revision: '7' },
      }
      expect(decisions[0]).toMatchObject({ ...pair, operation: 'review' })
      expect(screen.queryByRole('button', { name: '몰디에 연결' })).toBeNull()
      await user.click(screen.getByRole('button', { name: '담당자에게 연결' }))
      await screen.findByText(/연결했어요/)
      expect(decisions).toHaveLength(2)
      expect(decisions[1]).toMatchObject({
        ...pair,
        operation: 'confirm',
        confirmation_id: 'frozen',
      })
    } finally {
      api.mockRestore()
    }
  },
)

it.each(['off', 'on', 'unknown', 'skills'])(
  'explains omitted conversations only for general search with a confirmed restriction (%s)',
  async (scope) => {
    const api = vi.spyOn(client, 'apiFetch').mockImplementation(async (path) => {
      if (path === '/api/me/settings') {
        return {
          settings:
            scope === 'unknown' ? [] : [{ key: 'chat.past_conversations', value: scope === 'on' }],
        }
      }
      return { items: [], next_cursor: null }
    })
    try {
      const user = userEvent.setup()
      render(
        <Directory
          owner="member"
          orgId="current"
          conversation="chat"
          recipient={scope === 'skills' ? { id: 'agent', revision: '1' } : undefined}
        />,
      )
      await screen.findByText('일치하는 항목이 없어요.')
      expect(api.mock.calls.some(([path]) => path === '/api/me/settings')).toBe(false)
      expect(screen.queryByRole('link', { name: '내 에이전트' })).toBeNull()
      await user.type(screen.getByRole('searchbox'), '12월 주간회의')
      await screen.findByText('일치하는 항목이 없어요.')
      if (scope === 'off') {
        await screen.findByText(/과거 대화 참조.*이전 대화/)
        expect(await screen.findByRole('link', { name: '내 에이전트' })).toHaveAttribute(
          'href',
          '/agents',
        )
      } else {
        expect(screen.queryByText(/과거 대화 참조.*이전 대화/)).toBeNull()
        expect(screen.queryByRole('link', { name: '내 에이전트' })).toBeNull()
      }
      expect(api.mock.calls.filter(([path]) => path === '/api/me/settings')).toHaveLength(
        scope === 'skills' ? 0 : 1,
      )
    } finally {
      api.mockRestore()
    }
  },
)

it.each(['same', 'changed', 'revoked', 'logout'])(
  'restores only verified search results and focus after Back (%s)',
  async (variant) => {
    const cache = createTestQueryClient()
    const query = '사내 모임 일정'
    const user = userEvent.setup()
    const original = window.history.state
    const id = crypto.randomUUID()
    const entry = {
      kind: 'agent',
      id,
      label: '독서 모임 정리',
      revision: '2',
      allowed_intents: ['view', 'review_link'],
      url: '/agents/' + id,
    }
    let revoked = false
    const fetch = vi.spyOn(client, 'apiFetch').mockImplementation(async (path, init) => {
      if (path === '/api/me/settings')
        return { settings: [{ key: 'chat.past_conversations', value: false }] }
      expect(path).toBe('/api/moldy/candidates/search')
      const body = JSON.parse(String(init?.body))
      expect(body.intent_hint).toBe('view')
      return { items: !revoked && body.query === query ? [entry] : [], next_cursor: null }
    })
    function mount(orgId: string) {
      return render(
        <QueryClientProvider client={cache}>
          <SearchSheet orgId={orgId} owner="member" conversation="conversation" />
        </QueryClientProvider>,
      )
    }
    try {
      const first = mount('org')
      await user.click(screen.getByRole('button', { name: '통합 검색' }))
      await user.type(await screen.findByRole('searchbox'), query)
      const link = await screen.findByRole('link', { name: /독서 모임 정리/ })
      expect(link).toHaveAttribute('href', entry.url)
      expect(screen.queryByRole('button', { name: '담당자 스킬 관리' })).toBeNull()
      expect(await screen.findByText(/과거 대화 참조.*이전 대화/)).toBeVisible()
      const area = link.closest<HTMLElement>('[data-slot="sheet-content"]')
      if (!area) throw Error('Expected the search panel')
      area.scrollTop = 106
      document.addEventListener('click', (event) => event.preventDefault(), { once: true })
      await user.click(link)
      expect(JSON.stringify(window.history.state)).not.toContain(query)
      expect(JSON.stringify(window.history.state)).not.toContain(entry.label)
      expect(location.href).not.toContain(encodeURIComponent(query))
      first.unmount()
      if (variant === 'logout') cache.clear()
      if (variant === 'revoked') revoked = true
      mount(variant === 'changed' ? 'other' : 'org')
      if (variant === 'logout' || variant === 'changed') {
        expect(screen.queryByRole('searchbox')).toBeNull()
        expect(screen.queryByDisplayValue(query)).toBeNull()
      } else {
        expect(await screen.findByRole('searchbox')).toHaveValue(query)
        if (variant === 'same') {
          const result = await screen.findByRole('link', { name: /독서 모임 정리/ })
          expect(result).toHaveAttribute('href', entry.url)
          await waitFor(() => expect(result).toHaveFocus())
          expect(result.closest('[data-slot="sheet-content"]')?.scrollTop).toBe(106)
        } else {
          await screen.findByText('일치하는 항목이 없어요.')
          expect(screen.queryByText(entry.label)).toBeNull()
          await waitFor(() => expect(screen.getByRole('searchbox')).toHaveFocus())
        }
      }
      expect(
        fetch.mock.calls.every(([path]) =>
          ['/api/moldy/candidates/search', '/api/me/settings'].includes(path),
        ),
      ).toBe(true)
    } finally {
      fetch.mockRestore()
      window.history.replaceState(original, '')
      cache.clear()
    }
  },
)
