import { describe, expect, it, vi } from 'vitest'

import type { AgentTrigger } from '@/lib/types'
import { render, screen, userEvent, waitFor } from '../../../../../tests/test-utils'
import { ScheduleForm } from '../schedule-form'

vi.mock('@/lib/hooks/use-conversations', () => ({ useConversations: () => ({ data: [] }) }))
vi.mock('@/lib/hooks/use-schedule-preview', () => ({
  useSchedulePreview: () => ({
    data: { minimum_minutes: 5, next_runs: [] },
    isError: false,
    isFetching: false,
    refetch: vi.fn(),
  }),
}))

const LABEL = '멈출 조건 (선택)'

const trigger: AgentTrigger = {
  id: 'trigger-1',
  agent_id: 'agent-1',
  name: '매시간 재고 확인',
  trigger_type: 'interval',
  schedule_config: { interval_minutes: 60 },
  input_message: '창고별 재고를 확인해 줘',
  timezone: 'Asia/Seoul',
  conversation_policy: 'schedule_thread',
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
  stop_condition: '부산 창고 재고가 100개 이상이 되면',
  created_at: '2026-12-29T00:00:00Z',
  updated_at: '2026-12-29T00:00:00Z',
}

function open(value: AgentTrigger | null = trigger) {
  const onSubmit = vi.fn().mockResolvedValue(undefined)
  render(<ScheduleForm trigger={value} onSubmit={onSubmit} onCancel={vi.fn()} isEdit={!!value} />)
  return onSubmit
}

describe('ScheduleForm stop condition', () => {
  it('opens with the saved condition and explains what happens when it is met', () => {
    open()

    const field = screen.getByRole('textbox', { name: LABEL })
    expect(field).toHaveValue('부산 창고 재고가 100개 이상이 되면')
    expect(field).toHaveAttribute('maxlength', '500')
    expect(field).toHaveAccessibleDescription(/그 실행을 마친 뒤 예약을 일시정지해요/)
  })

  it('sends a changed condition', async () => {
    const onSubmit = open()
    const field = screen.getByRole('textbox', { name: LABEL })
    await userEvent.clear(field)
    await userEvent.type(field, '부산 창고 재고가 200개 이상이 되면')
    await userEvent.click(screen.getByRole('button', { name: '예약 실행 수정' }))

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1))
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      stop_condition: '부산 창고 재고가 200개 이상이 되면',
    })
  })

  it('leaves an untouched condition out so the reason it paused stays', async () => {
    const onSubmit = open()
    await userEvent.click(screen.getByRole('button', { name: '예약 실행 수정' }))

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1))
    expect(onSubmit.mock.calls[0][0]).not.toHaveProperty('stop_condition')
  })

  it('hides the condition for a schedule that runs once', async () => {
    open(null)
    expect(screen.getByRole('textbox', { name: LABEL })).toHaveValue('')

    await userEvent.click(screen.getByRole('button', { name: '1회' }))
    expect(screen.queryByRole('textbox', { name: LABEL })).not.toBeInTheDocument()
  })
})
