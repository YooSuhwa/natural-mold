import { describe, expect, it } from 'vitest'

import type { AgentTrigger } from '@/lib/types'

import {
  buildScheduleRequest,
  scheduleEndLocal,
  scheduleInstant,
  getDefaultScheduleFormState,
  parseTriggerToForm,
  type ScheduleFormState,
  type ScheduleRequestOptions,
} from './schedule-form-state'

const baseTrigger: AgentTrigger = {
  id: 'trigger-1',
  agent_id: 'agent-1',
  name: 'Morning digest',
  trigger_type: 'cron',
  schedule_config: { cron_expression: '30 9 * * 1,3' },
  input_message: 'Run digest',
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
  auto_pause_after_failures: null,
  approval_policy: 'inbox',
  created_at: '2026-06-17T00:00:00Z',
  updated_at: '2026-06-17T00:00:00Z',
}

it.each(['Asia/Seoul', 'UTC', 'America/New_York'])(
  'preserves local time without a UTC offset in %s',
  (timezone) => {
    const trigger = {
      ...baseTrigger,
      timezone,
      trigger_type: 'one_time' as const,
      schedule_config: { scheduled_at: '2031-01-02T09:30:00' },
    }
    expect(parseTriggerToForm(trigger).scheduledAt).toBe('2031-01-02T09:30')
  },
)

it('distinguishes a local schedule from a UTC end time and keeps explicit offsets', () => {
  expect(scheduleEndLocal('2031-01-02T00:30:00', 'Asia/Seoul')).toBe('2031-01-02T09:30')
  expect(scheduleInstant('2031-01-02T09:30:45', 'Asia/Seoul').toISOString()).toBe(
    '2031-01-02T00:30:45.000Z',
  )
  expect(scheduleInstant('2031-01-02T09:30:45+08:00', 'Asia/Seoul').toISOString()).toBe(
    '2031-01-02T01:30:45.000Z',
  )
})

const baseOptions: ScheduleRequestOptions = {
  name: ' Weekly digest ',
  defaultMessage: '예약한 작업을 실행해 주세요.',
  inputMessage: ' Summarize ',
  conversationPolicy: 'selected_conversation',
  targetConversationId: ' conv-1 ',
  maxRuns: '3',
  endAt: '2030-01-02T09:30',
  autoPauseAfterFailures: '2',
  maxRunsLimited: true,
  autoPauseEnabled: true,
}

function state(overrides: Partial<ScheduleFormState>): ScheduleFormState {
  return {
    ...getDefaultScheduleFormState(new Date('2026-06-17T00:00:00Z')),
    ...overrides,
  }
}

describe('schedule form state helpers', () => {
  it.each(['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'])(
    'round trips %s using scheduler numbering',
    (day) => {
      const index = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'].indexOf(day)
      for (const value of [day, String(index)]) {
        const cron_expression = '0 9 * * ' + value
        const form = parseTriggerToForm({
          ...baseTrigger,
          timezone: 'UTC',
          schedule_config: { cron_expression },
        })
        expect(form.weekdays).toEqual(new Set([index]))
        expect(buildScheduleRequest(form, baseOptions)).toMatchObject({
          timezone: 'UTC',
          schedule_config: { cron_expression },
        })
      }
    },
  )
  it.each(['0 9 * * 1-5', '*/15 9 * * *', '0 9 1 2 1', '0 9 * 1 *', '0 9 * * 0,wed'])(
    'preserves advanced %s',
    (cron_expression) => {
      const form = parseTriggerToForm({ ...baseTrigger, schedule_config: { cron_expression } })
      expect(form.type).toBe('advanced')
      expect(buildScheduleRequest(form, baseOptions).schedule_config).toEqual({ cron_expression })
    },
  )
  it('never turns an empty week into every day', () => {
    expect(() => buildScheduleRequest(state({ type: 'weekly' }), baseOptions)).toThrow()
  })
  it('sends the stop condition as one line and leaves an unchanged one out', () => {
    const request = (options: Partial<ScheduleRequestOptions>, form = state({})) =>
      buildScheduleRequest(form, { ...baseOptions, ...options })

    expect(request({ stopCondition: '  재고가\n100개  이상이면 ' })).toMatchObject({
      stop_condition: '재고가 100개 이상이면',
    })
    expect(request({ stopCondition: ' ' })).toMatchObject({ stop_condition: null })
    expect(
      request({
        stopCondition: '재고가 100개 이상이면',
        savedStopCondition: '재고가 100개 이상이면',
      }),
    ).not.toHaveProperty('stop_condition')
    expect(
      request({ stopCondition: '', savedStopCondition: '재고가 100개 이상이면' }),
    ).toMatchObject({ stop_condition: null })
  })
  it('never sends a stop condition for a one-time schedule', () => {
    const form = state({ type: 'one_time', scheduledAt: '2030-01-01T09:00' })
    expect(
      buildScheduleRequest(form, { ...baseOptions, stopCondition: '재고가 100개 이상이면' }),
    ).toMatchObject({ trigger_type: 'one_time', stop_condition: null })
  })
  it('parses a weekly cron trigger into form state', () => {
    const form = parseTriggerToForm(baseTrigger, new Date('2026-06-17T00:00:00Z'))

    expect(form.type).toBe('weekly')
    expect(form.hour).toBe('09')
    expect(form.minute).toBe('30')
    expect(form.weekdays).toEqual(new Set([1, 3]))
  })

  it('builds a weekly cron request with shared schedule options', () => {
    const request = buildScheduleRequest(
      state({
        type: 'weekly',
        hour: '09',
        minute: '30',
        weekdays: new Set([3, 1]),
      }),
      baseOptions,
    )

    expect(request).toMatchObject({
      name: 'Weekly digest',
      trigger_type: 'cron',
      schedule_config: { cron_expression: '30 09 * * tue,thu' },
      input_message: 'Summarize',
      timezone: 'Asia/Seoul',
      conversation_policy: 'selected_conversation',
      target_conversation_id: 'conv-1',
      max_runs: 3,
      auto_pause_after_failures: 2,
    })
    expect(request.end_at).toBe('2030-01-02T00:30:00.000Z')
  })

  it('falls back to the default prompt and unlimited limits', () => {
    const request = buildScheduleRequest(state({ type: 'minutes', intervalMinutes: 20 }), {
      ...baseOptions,
      inputMessage: '   ',
      conversationPolicy: 'schedule_thread',
      targetConversationId: 'conv-1',
      maxRunsLimited: false,
      autoPauseEnabled: false,
    })

    expect(request).toMatchObject({
      trigger_type: 'interval',
      schedule_config: { interval_minutes: 20 },
      input_message: '예약한 작업을 실행해 주세요.',
      target_conversation_id: null,
      max_runs: null,
      auto_pause_after_failures: null,
    })
  })

  it('sends the approval policy the schedule chose (plan 17.3)', () => {
    const request = buildScheduleRequest(state({ type: 'minutes', intervalMinutes: 30 }), {
      ...baseOptions,
      approvalPolicy: 'blocked',
    })
    expect(request.approval_policy).toBe('blocked')
    const unset = buildScheduleRequest(state({ type: 'minutes', intervalMinutes: 30 }), baseOptions)
    expect('approval_policy' in unset).toBe(false)
  })
})
