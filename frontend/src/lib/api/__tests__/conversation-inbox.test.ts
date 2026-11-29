import { expect, it, vi } from 'vitest'
import { conversationInboxApi } from '../conversation-inbox'
import { apiFetch } from '../client'

vi.mock('../client', () => ({ apiFetch: vi.fn() }))

const row = {
  id: 'steer-1',
  kind: 'steer',
  source: 'subagent_result',
  status: 'held',
  placement: 'held',
  text: 'An async subagent task you started has an update.',
  run_id: 'run-1',
  sender_conversation_id: 'child-conversation',
  sender_run_id: 'child-run',
  sender_task_id: 'task-1',
  created_at: '2026-11-29T10:00:00Z',
}

it('lists what waits in the encoded conversation', async () => {
  vi.mocked(apiFetch).mockResolvedValueOnce([
    row,
    {
      ...row,
      id: 'input-1',
      kind: 'input',
      source: 'user_message',
      placement: 'next_run',
      text: null,
    },
  ])
  const signal = new AbortController().signal

  const items = await conversationInboxApi.list('conversation/one', signal)

  expect(apiFetch).toHaveBeenCalledWith('/api/conversations/conversation%2Fone/inbox', { signal })
  expect(items.map((item) => [item.id, item.kind, item.placement])).toEqual([
    ['steer-1', 'steer', 'held'],
    ['input-1', 'input', 'next_run'],
  ])
})

it('refuses a row whose placement it does not know', async () => {
  vi.mocked(apiFetch).mockResolvedValueOnce([{ ...row, placement: 'someday' }])
  await expect(conversationInboxApi.list('conversation-1')).rejects.toThrow()
})
