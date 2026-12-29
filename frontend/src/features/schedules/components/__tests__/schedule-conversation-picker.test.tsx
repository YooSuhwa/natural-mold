import { expect, it, vi } from 'vitest'

import type { AgentTrigger, Conversation } from '@/lib/types'
import { render, screen, userEvent } from '../../../../../tests/test-utils'
import { ScheduleForm } from '../schedule-form'

const ACTIVE_AT = '2026-12-01T00:00:00Z'
const RENAMED_AT = '2026-12-28T00:00:00Z'

vi.mock('@/lib/hooks/use-conversations', () => ({
  useConversations: () => ({
    data: [
      {
        id: 'conversation-1',
        agent_id: 'agent-1',
        title: '재고 점검',
        is_pinned: false,
        unread_count: 0,
        last_read_at: null,
        last_unread_at: null,
        last_activity_source: 'user',
        last_activity_at: '2026-12-01T00:00:00Z',
        created_at: '2026-11-30T00:00:00Z',
        updated_at: '2026-12-28T00:00:00Z',
      } satisfies Conversation,
    ],
  }),
}))
vi.mock('@/lib/hooks/use-schedule-preview', () => ({
  useSchedulePreview: () => ({
    data: { minimum_minutes: 5, next_runs: [] },
    isError: false,
    isFetching: false,
    refetch: vi.fn(),
  }),
}))

const trigger = {
  id: 'trigger-1',
  agent_id: 'agent-1',
  name: '매시간 재고 확인',
  trigger_type: 'interval',
  schedule_config: { interval_minutes: 60 },
  input_message: '재고를 확인해 줘',
  timezone: 'Asia/Seoul',
  conversation_policy: 'selected_conversation',
  schedule_conversation_id: null,
  target_conversation_id: null,
  status: 'active',
  last_run_at: null,
  next_run_at: null,
  last_status: null,
  last_error: null,
  run_count: 0,
  failure_count: 0,
  max_runs: null,
  end_at: null,
  auto_pause_after_failures: 10,
  approval_policy: 'inbox',
  created_at: ACTIVE_AT,
  updated_at: ACTIVE_AT,
} satisfies AgentTrigger

function shown(value: string) {
  return new Intl.DateTimeFormat('ko-KR', {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  }).format(new Date(value))
}

it('shows when each conversation was last active in the picker', async () => {
  render(<ScheduleForm trigger={trigger} onSubmit={vi.fn()} onCancel={vi.fn()} isEdit />)

  await userEvent.click(screen.getByRole('combobox', { name: '기존 대화 선택' }))

  const option = screen.getByRole('option', { name: /재고 점검/ })
  expect(option).toHaveTextContent(shown(ACTIVE_AT))
  expect(option).not.toHaveTextContent(shown(RENAMED_AT))
})
