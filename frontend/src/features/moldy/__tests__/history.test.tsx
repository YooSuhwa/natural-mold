import { it, expect, vi, afterEach } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import * as client from '@/lib/api/client'
import { HistoryPanel } from '../history'

afterEach(() => vi.restoreAllMocks())

it('opens only the selected authorized reference and drops it when the search changes', async () => {
  const user = userEvent.setup()
  const item = {
    ref: 'stamp',
    role: 'user',
    at: null,
    seq: 120,
    text: '봄맞이 기획',
    partial: false,
  }
  const api = vi
    .spyOn(client, 'apiFetch')
    .mockResolvedValueOnce({ items: [item] })
    .mockResolvedValueOnce({
      items: [item, { ...item, seq: 121, ref: 'other', role: 'assistant', text: '행사 일정' }],
    })
  const main = {
    main_generation: 2,
    context_revision: 3,
    main_conversation_id: crypto.randomUUID(),
    checkpoint_id: null,
  }
  render(
    <HistoryPanel owner="me" orgId="org" conversation={main.main_conversation_id} main={main} />,
  )
  const input = screen.getByRole('textbox')
  await user.type(input, '봄맞이{Enter}')
  expect(await screen.findByText('봄맞이 기획')).toBeVisible()
  await user.click(screen.getByRole('button', { name: /앞뒤|nearby/ }))
  expect(await screen.findByText('행사 일정')).toBeVisible()
  expect(api).toHaveBeenCalledTimes(2)
  expect(api.mock.calls[1][0]).toBe('/api/moldy/history')
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({
    kind: 'history_range',
    query: 'stamp',
    focus: '봄맞이',
    main,
    conversation_id: main.main_conversation_id,
    cursor: null,
  })
  await user.type(input, '2')
  expect(screen.queryByText('행사 일정')).toBeNull()
  expect(api).toHaveBeenCalledTimes(2)
})

it('opens the latest timeline across executions and clears it on editing', async () => {
  const user = userEvent.setup()
  const api = vi.spyOn(client, 'apiFetch').mockResolvedValue({
    items: [
      { ref: 'prev', role: 'assistant', at: null, seq: 120, text: '이전 보고서', partial: false },
    ],
  })
  const conversation = crypto.randomUUID()
  const main = {
    main_generation: 1,
    context_revision: 3,
    checkpoint_id: null,
    main_conversation_id: crypto.randomUUID(),
  }
  render(<HistoryPanel owner="owner" orgId="org" conversation={conversation} main={main} />)
  expect(api).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '최근 대화 보기' }))
  expect(await screen.findByText('이전 보고서')).toBeVisible()
  expect(JSON.parse(String(api.mock.calls[0][1]?.body))).toEqual({
    conversation_id: conversation,
    main,
    kind: 'timeline',
    query: '',
    cursor: null,
  })
  await user.type(screen.getByRole('textbox'), '행사')
  expect(screen.queryByText('이전 보고서')).toBeNull()
})

it('gives the same policy guidance for inaccessible history without exposing previous text', async () => {
  const user = userEvent.setup()
  vi.spyOn(client, 'apiFetch')
    .mockResolvedValueOnce({
      items: [
        { ref: 'old', role: 'user', at: null, seq: 1, text: '예전 회의 자료', partial: false },
      ],
    })
    .mockRejectedValueOnce(new client.ApiError(404, 'NOT_FOUND', 'internal'))
  const main = {
    main_generation: 1,
    context_revision: 3,
    checkpoint_id: null,
    main_conversation_id: crypto.randomUUID(),
  }
  render(<HistoryPanel owner="member" orgId="org" conversation="chat" main={main} />)
  const recent = screen.getByRole('button', { name: '최근 대화 보기' })
  await user.click(recent)
  await screen.findByText('예전 회의 자료')
  await user.click(recent)
  await screen.findByText(/과거 대화 참조.*권한/)
  expect(screen.queryByText('예전 회의 자료')).toBeNull()
  expect(screen.queryByText('internal')).toBeNull()
})

it('returns to the authorized result and focus after reading a range on another page', async () => {
  const main = {
    main_generation: 1,
    context_revision: 1,
    main_conversation_id: crypto.randomUUID(),
    checkpoint_id: null,
  }
  const first = { ref: 'first', role: 'user', at: null, seq: 6, text: '회의 1', partial: false }
  const second = { ...first, ref: 'second', seq: 3, text: '회의 2' }
  const fetch = vi.spyOn(client, 'apiFetch').mockImplementation(async (_path, opts) => {
    const command = JSON.parse(String(opts?.body))
    if (command.kind === 'history_range')
      return { items: [{ ...second, text: '앞뒤 원문' }], cursor: null }
    return command.cursor ? { items: [second], cursor: null } : { items: [first], cursor: 'next' }
  })
  const user = userEvent.setup()
  render(
    <div data-slot="sheet-content" data-testid="pane">
      <HistoryPanel owner="user" orgId="org" conversation="id" main={main} />
    </div>,
  )
  await user.type(screen.getByRole('textbox'), '회의{Enter}')
  await user.click(await screen.findByRole('button', { name: '이전 결과 더 보기' }))
  await screen.findByText('회의 2')
  const pane = screen.getByTestId('pane')
  pane.scrollTop = 138
  await user.click(screen.getAllByRole('button', { name: '앞뒤 대화 보기' })[1])
  await screen.findByText('앞뒤 원문')
  expect(pane.scrollTop).toBe(0)
  await user.click(screen.getByRole('button', { name: '검색 결과로 돌아가기' }))
  await screen.findByText('회의 2')
  await waitFor(() =>
    expect(screen.getAllByRole('button', { name: '앞뒤 대화 보기' })[1]).toHaveFocus(),
  )
  expect(pane.scrollTop).toBe(138)
  expect(screen.getByRole('textbox')).toHaveValue('회의')
  expect(screen.queryByText('앞뒤 원문')).toBeNull()
  expect(fetch.mock.calls.map(([, opts]) => JSON.parse(String(opts?.body)).kind)).toEqual([
    'history',
    'history',
    'history_range',
    'history',
    'history',
  ])
})
