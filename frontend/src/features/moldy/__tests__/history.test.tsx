import { it, expect, vi, afterEach } from 'vitest'
import { render, screen, userEvent } from '../../../../tests/test-utils'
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
