import { cleanup } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import { afterEach, describe, expect, it } from 'vitest'

import type { TriggerRun } from '@/lib/types'
import enMessages from '../../../../../messages/en.json'
import { render, screen } from '../../../../../tests/test-utils'
import { ScheduleRunList } from '../schedule-run-list'
import { TriggerFailure } from '../trigger-stop-reason'

const RUN = {
  id: 'run-1',
  trigger_id: 't-1',
  agent_id: 'agent-1',
  user_id: 'u-1',
  conversation_id: null,
  status: 'failed',
  source: 'scheduled',
  input_message: 'hi',
  error_message: 'run_failed',
  output_preview: null,
  duration_ms: null,
  thread_id: '35d196fd-0000-4000-8000-000000000000',
  checkpoint_id: null,
  trace_id: null,
  started_at: '2026-12-26T00:00:00Z',
  finished_at: null,
  created_at: '2026-12-26T00:00:00Z',
} as TriggerRun

function list(run: Partial<TriggerRun>) {
  return (
    <ScheduleRunList
      runs={[{ ...RUN, ...run }]}
      loading={false}
      labels={{ runNow: 'now', scheduled: 'sched', openConversation: 'open', empty: 'none' }}
      formatDate={(value) => value ?? ''}
    />
  )
}

describe('ScheduleRunList', () => {
  afterEach(cleanup)

  it('explains a failed run without raw text, a raw status or an internal id', () => {
    render(list({ error_message: 'upstream http://internal.example.test refused' }))

    expect(screen.getByText('실패')).toBeInTheDocument()
    expect(
      screen.getByText('실행 중에 문제가 생겨 끝내지 못했어요. 잠시 뒤에 다시 실행해 주세요.'),
    ).toBeInTheDocument()
    expect(document.body).not.toHaveTextContent(/internal\.example\.test|failed|thread|35d196fd/)
  })

  it('tells causes apart by code in both languages', () => {
    const { unmount } = render(list({ error_message: 'provider_timeout' }))
    expect(screen.getByText(/모델 응답 시간이 초과됐어요/)).toBeInTheDocument()
    unmount()

    const truncated = render(list({ error_message: 'output_truncated' }))
    expect(screen.getByText(/출력 한도.*요청을 나누거나/)).toBeInTheDocument()
    truncated.unmount()

    render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        {list({ error_message: 'llm_credential_required' })}
      </NextIntlClientProvider>,
    )
    expect(screen.getByText('Failed')).toBeInTheDocument()
    expect(screen.getByText(/The model's key can't be used/)).toBeInTheDocument()
  })

  it.each([
    ['call_limit_reached', /한도를 늘리거나 예약 작업을 줄여/, /Raise the limit/],
    ['repeated_steps', /같은 작업을 되풀이하고 결과가 바뀌지 않아/, /repeating the same step/],
    ['team_wait_skipped', /하위 에이전트의 결과를 기다리지 않아/, /did not wait/],
    ['approval_canceled', /승인 요청이 취소되어/, /approval request was canceled/],
    ['run_canceled', /실행이 취소되어/, /run was canceled/],
    ['provider_disconnected', /모델 서버와의 연결이/, /connection to the model server/],
    ['provider_temporarily_unavailable', /일시적인 장애/, /temporarily unavailable/],
    ['provider_rate_limited', /요청이 너무 많/, /too many requests/],
    ['provider_access_denied', /모델을 사용할 권한/, /permission to use/],
    ['provider_invalid_request', /요청 형식/, /request format/],
    ['provider_failed', /모델이 요청을 처리하지/, /model couldn't process/],
    ['provider_insufficient_balance', /잔액이 부족해요/, /insufficient credit/],
    ['provider_model_retired', /더 이상 사용할 수 없어요/, /no longer available/],
    ['provider_context_exceeded', /한 번에 읽을 수 있는 분량/, /context window/],
    ['external_service_timeout', /외부 서비스가 제때/, /took too long to respond/],
    ['external_service_disconnected', /외부 서비스와의 연결이/, /connection to an external/],
    ['external_service_failed', /외부 서비스가 요청을/, /couldn't process the request/],
    ['external_address_blocked', /허용되지 않은 주소여서/, /address isn't allowed/],
    ['external_address_unknown', /연결할 주소를 찾지/, /address couldn't be found/],
  ])('says what to do about %s', (error, ko, en) => {
    const korean = render(<TriggerFailure error={error} />)
    expect(screen.getByText(ko)).toBeInTheDocument()
    korean.unmount()

    render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <TriggerFailure error={error} />
      </NextIntlClientProvider>,
    )
    expect(screen.getByText(en)).toBeInTheDocument()
  })

  it('points at the prompt when the policy refused it', () => {
    const refused = {
      reasonCode: 'guardrail_blocked',
      error: '보호 정책에 따라 처리할 수 없습니다.',
    }
    const korean = render(<TriggerFailure {...refused} />)
    expect(screen.getByText(/프롬프트에서 개인정보나 비밀번호를 빼 주세요/)).toBeInTheDocument()
    korean.unmount()

    render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <TriggerFailure {...refused} />
      </NextIntlClientProvider>,
    )
    expect(screen.getByText(/from the schedule's prompt/)).toBeInTheDocument()
  })

  it('shows no failure text for a run that worked', () => {
    render(list({ status: 'success', error_message: null }))
    expect(screen.getByText('성공')).toBeInTheDocument()
    expect(screen.queryByText(/못했어요/)).toBeNull()
  })

  it.each([
    [
      'scheduled',
      '멈출 조건이 충족됐다고 판단했어요. 부산 창고 재고가 132개로 확인됐습니다.',
      'The agent found the stop condition met. 부산 창고 재고가 132개로 확인됐습니다.',
    ],
    [
      'run_now',
      '멈출 조건이 충족됐다고 판단했어요. 직접 실행한 것이라 예약은 계속돼요. 부산 창고 재고가 132개로 확인됐습니다.',
      'The agent found the stop condition met. You ran this yourself, so the schedule keeps running. 부산 창고 재고가 132개로 확인됐습니다.',
    ],
  ] as const)('shows why a %s run judged the stop condition met', (source, ko, en) => {
    const run = {
      source,
      status: 'success',
      error_message: null,
      stop_reason: '부산 창고 재고가 132개로 확인됐습니다.',
    } as const
    const korean = render(list(run))
    expect(screen.getByText(ko)).toBeInTheDocument()
    korean.unmount()

    render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        {list(run)}
      </NextIntlClientProvider>,
    )
    expect(screen.getByText(en)).toBeInTheDocument()
  })

  it('keeps the stop reason of a blocked schedule', () => {
    render(<TriggerFailure error="permission_revoked: AGENT_NOT_FOUND" />)
    expect(screen.getByText('정지 사유: 실행 권한이 회수되었어요')).toBeInTheDocument()
  })
})
