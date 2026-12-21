import { it, vi, expect, afterEach } from 'vitest'
import { act, fireEvent } from '@testing-library/react'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import * as client from '@/lib/api/client'
import type { ConversationOptions } from '@/components/chat/moldy-chat-options'
import { MainConversation } from '@/lib/ag-ui/main-conversation'
import { finishOrgSwitch } from '@/lib/org-scope/org-scope-signal'
import { MoldyHome } from '../home'
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'me' } }) }))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: { id: 'org' } }),
}))
vi.mock('@/components/chat/moldy-chat', () => ({
  MoldyChat: (props: ConversationOptions & { conversationId: string }) => (
    <>
      <input aria-label="draft" />
      <MainConversation.Consumer>
        {(binding) => (
          <>
            <button onClick={() => binding?.onMainConflict?.('pending question')}>conflict</button>
            <output>{binding?.executionId}</output>
            <output>{binding?.model?.context_window}</output>
            <output>{binding?.recoveredDraft?.text}</output>
          </>
        )}
      </MainConversation.Consumer>
      {['saved', 'new'].map((runId) => (
        <button
          key={runId}
          onClick={() =>
            props.onHistoryChange?.({
              conversationId: props.conversationId,
              runId,
              runStatus: 'completed',
              messageCount: 2,
              ready: true,
              loading: false,
              failed: false,
              retry: () => undefined,
            })
          }
        >
          {runId} turn
        </button>
      ))}
      <button onClick={() => props.onStreamEnd?.(false)}>settled</button>
      <button onClick={() => props.onRuntimeStatusChange?.('running')}>running</button>
      <button onClick={() => props.onRuntimeStatusChange?.('idle')}>idle</button>
      <button
        onClick={() =>
          props.onHistoryChange?.({
            conversationId: props.conversationId,
            runId: 'next',
            messageCount: 5,
            ready: true,
            loading: false,
            failed: false,
            retry: () => undefined,
          })
        }
      >
        history
      </button>
    </>
  ),
}))
afterEach(() => {
  vi.restoreAllMocks()
})
it.each([
  ['context only', {}, true],
  ['generation', { main_generation: 2 }, false],
  ['main', { main_conversation_id: crypto.randomUUID() }, false],
  ['agent', { agent_id: 'replacement' }, false],
  ['older revision', { context_revision: 1 }, false],
  ['organization', {}, false],
] as const)(
  'checks %s before offering an unsent question on the refreshed home',
  async (change, overrides, allowed) => {
    const initial = {
      agent_id: 'agent',
      status: 'ready',
      models: [{ id: 'model', display_name: 'scripted' }],
      main_conversation_id: crypto.randomUUID(),
      main_generation: 1,
      execution_conversation_id: crypto.randomUUID(),
      context_revision: 2,
      checkpoint_id: null,
      capabilities: { main_context_v1: true, protected_text_actions: [] },
    }
    const newer = {
      ...initial,
      context_revision: 3,
      execution_conversation_id: crypto.randomUUID(),
      ...overrides,
    }
    const api = vi
      .spyOn(client, 'apiFetch')
      .mockResolvedValueOnce(initial)
      .mockImplementation(async () => {
        if (change === 'organization') finishOrgSwitch()
        return newer
      })
    const user = userEvent.setup()
    render(<MoldyHome />)
    await screen.findByText(initial.execution_conversation_id)
    await user.click(screen.getByText('conflict'))
    await screen.findByText(newer.execution_conversation_id)
    if (allowed) expect(await screen.findByText('pending question')).toBeVisible()
    else expect(screen.queryByText('pending question')).toBeNull()
    expect(api).toHaveBeenCalledTimes(2)
    expect(JSON.stringify(api.mock.calls)).not.toContain('pending question')
  },
)

it.each([false, true])(
  'keeps only the active topic editable with a saved main %s',
  async (saved) => {
    const user = userEvent.setup()
    const execution = saved ? crypto.randomUUID() : null
    let generation = 1
    const request = vi.spyOn(client, 'apiFetch').mockImplementation(async (url) => {
      if (url === '/api/documents/capabilities') return { formats: { txt: 'text/plain' } }
      if (url !== '/api/moldy/home') return {}
      return {
        agent_id: 'agent',
        status: 'ready',
        models: [],
        main_conversation_id: execution,
        main_generation: generation,
        execution_conversation_id: execution,
        context_revision: 1,
        checkpoint_id: null,
        capabilities: { main_context_v1: true, protected_text_actions: [] },
      }
    })
    const first = '질문하거나 할 일을 적어 주세요.'
    const go = (name: string) => user.click(screen.getByRole('button', { name }))
    render(<MoldyHome />)
    const initial = await screen.findByRole('textbox', { name: saved ? 'draft' : first })
    await user.type(initial, '회의 시각')
    await go('별도 대화')
    expect(screen.getAllByRole('textbox')).toHaveLength(1)
    const other = screen.getByRole('textbox', { name: first })
    expect(other).toHaveValue('')
    await user.type(other, '도서관 방문')
    const picker = other.closest('div')?.querySelector<HTMLInputElement>('input[type=file]')
    if (!picker) throw new Error('Expected the separate topic attachment picker')
    await user.upload(picker, new File(['book'], '책 목록.txt', { type: 'text/plain' }))
    expect(screen.getByText('책 목록.txt')).toBeVisible()
    await go('메인으로')
    expect(screen.getAllByRole('textbox')).toHaveLength(1)
    expect(screen.getByRole('textbox', { name: saved ? 'draft' : first })).toHaveValue('회의 시각')
    expect(screen.queryByText('책 목록.txt')).not.toBeVisible()
    await go('별도 대화')
    expect(screen.getByRole('textbox', { name: first })).toHaveValue('도서관 방문')
    expect(screen.getByText('책 목록.txt')).toBeVisible()
    if (saved) {
      await go('메인으로')
      generation++
      await go('settled')
      await waitFor(() => expect(screen.getByRole('textbox', { name: 'draft' })).toHaveValue(''))
      await go('별도 대화')
      expect(screen.getByRole('textbox', { name: first })).toHaveValue('')
      expect(screen.queryByText('책 목록.txt')).toBeNull()
    }
    expect(request.mock.calls.filter(([path]) => path.endsWith('/sessions'))).toHaveLength(0)
  },
)

it('accepts restored history once and refreshes a different run with the same message count', async () => {
  const execution = crypto.randomUUID()
  const api = vi.spyOn(client, 'apiFetch').mockResolvedValue({
    agent_id: 'agent',
    status: 'ready',
    models: [],
    main_conversation_id: execution,
    main_generation: 1,
    execution_conversation_id: execution,
    context_revision: 1,
    checkpoint_id: null,
    capabilities: { main_context_v1: true, access_v1: true, protected_text_actions: [] },
    access: {
      preferred: 'standard',
      effective: 'standard',
      model_busy: false,
      revision: 'a'.repeat(64),
      options: {
        read_only: { enabled: true },
        standard: { enabled: true },
        full: { enabled: false },
      },
    },
    delegation_instruction_ref: 'saved',
  })
  render(<MoldyHome />)
  const restored = await screen.findByText('saved turn')
  vi.useFakeTimers()
  try {
    fireEvent.click(restored)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(250)
    })
    expect(api).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByText('new turn'))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(250)
    })
    expect(api).toHaveBeenCalledTimes(2)
  } finally {
    vi.useRealTimers()
  }
})

it('refreshes after a plain turn, an approval and queued history without losing unsent text', async () => {
  const user = userEvent.setup()
  const execution = crypto.randomUUID()
  let source: string | null = null
  const api = vi.spyOn(client, 'apiFetch').mockImplementation(async () => ({
    agent_id: 'agent',
    status: 'ready',
    models: [{ id: 'model', display_name: 'scripted', context_window: 32000 }],
    main_conversation_id: execution,
    main_generation: 1,
    execution_conversation_id: execution,
    context_revision: 1,
    checkpoint_id: null,
    capabilities: { main_context_v1: true, protected_text_actions: [] },
    builder_instruction_ref: source,
    can_start_self_task: !!source,
    instruction_ref: source,
  }))
  render(<MoldyHome />)
  const draft = await screen.findByRole('textbox', { name: 'draft' })
  expect(screen.getByText('32000')).toBeVisible()
  await user.type(draft, 'unsent')
  const checkBuild = async (available: boolean) => {
    await user.click(screen.getByRole('button', { name: '더보기' }))
    expect(await screen.findByRole('menuitem', { name: '맡긴 일' })).toBeVisible()
    if (available) {
      expect(await screen.findByRole('menuitem', { name: '에이전트 만들기' })).toBeVisible()
    } else {
      await waitFor(() =>
        expect(screen.queryByRole('menuitem', { name: '에이전트 만들기' })).toBeNull(),
      )
    }
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())
  }
  await checkBuild(false)
  source = crypto.randomUUID()
  await user.click(screen.getByText('settled'))
  await checkBuild(true)
  source = null
  await user.click(screen.getByText('running'))
  await user.click(screen.getByText('idle'))
  await checkBuild(false)
  source = crypto.randomUUID()
  await user.click(screen.getByText('history'))
  await checkBuild(true)
  expect(screen.getByRole('textbox', { name: 'draft' })).toBe(draft)
  expect(draft).toHaveValue('unsent')
  expect(api.mock.calls.every(([path]) => path === '/api/moldy/home')).toBe(true)
})

it('keeps the current chat until the owner continues and retries a lost handover with the same key', async () => {
  const user = userEvent.setup()
  const old = crypto.randomUUID(),
    next = crypto.randomUUID()
  let attempts = 0
  const api = vi.spyOn(client, 'apiFetch').mockImplementation(async (path) => {
    if (path === '/api/moldy/sessions' && ++attempts === 1) throw new Error('lost')
    return {
      agent_id: 'agent',
      status: 'ready',
      models: [],
      main_generation: 2,
      main_conversation_id: old,
      context_revision: attempts > 1 ? 5 : 4,
      checkpoint_id: null,
      execution_conversation_id: attempts > 1 ? next : old,
      handover_required: attempts < 2,
      capabilities: { main_context_v1: true, protected_text_actions: [] },
    }
  })
  render(<MoldyHome />)
  const draft = await screen.findByRole('textbox', { name: 'draft' })
  await user.type(draft, '계속할 일')
  const action = await screen.findByRole('button', { name: '대화 이어가기' })
  expect(api).toHaveBeenCalledTimes(1)
  await user.click(action)
  expect(await screen.findByRole('alert')).toBeVisible()
  expect(draft).toHaveValue('계속할 일')
  await user.click(action)
  await waitFor(() => expect(screen.queryByRole('button', { name: '대화 이어가기' })).toBeNull())
  const requests = api.mock.calls
    .filter(([p]) => p.endsWith('/sessions'))
    .map(([, init]) => JSON.parse(String(init?.body)))
  expect(requests).toHaveLength(2)
  expect(requests[0]).toEqual(requests[1])
  expect(requests[0]).toMatchObject({
    intent: 'continue',
    mode: 'main',
    expected_generation: 2,
    previous: {
      conversation_id: old,
      main: {
        main_conversation_id: old,
        context_revision: 4,
        main_generation: 2,
        checkpoint_id: null,
      },
    },
  })
  expect(screen.getByRole('textbox', { name: 'draft' })).not.toBe(draft)
})
