import { describe, expect, it } from 'vitest'

import { render, screen } from '../../../../tests/test-utils'
import type { SkillEvaluationRun } from '@/lib/types/skill-evaluation'

import { SkillEvaluationRunDetail } from '../skill-evaluation-run-detail'

function failedRun(): SkillEvaluationRun {
  return {
    id: 'run-failed',
    skill_id: 'skill-1',
    evaluation_set_id: 'set-1',
    status: 'failed',
    summary: null,
    benchmark: null,
    case_results: null,
    error_message: 'runner failed before grading',
    created_at: '2026-06-01T00:00:00Z',
    updated_at: '2026-06-01T00:01:00Z',
    completed_at: '2026-06-01T00:01:00Z',
  }
}

function completedRun(usage: SkillEvaluationRun['usage']): SkillEvaluationRun {
  return {
    id: 'run-1',
    skill_id: 'skill-1',
    evaluation_set_id: 'set-1',
    status: 'completed',
    summary: { pass_rate: 1 },
    benchmark: null,
    usage,
    case_results: [],
    error_message: null,
    created_at: '2026-06-01T00:00:00Z',
    updated_at: '2026-06-01T00:01:00Z',
    completed_at: '2026-06-01T00:01:00Z',
  }
}

describe('SkillEvaluationRunDetail', () => {
  it.each([
    [
      'skill_held',
      '스킬 검사 결과를 확인할 수 없어 평가를 멈췄어요. 스킬의 검사 상태를 확인해 주세요.',
    ],
    [
      'interrupted: process restarted',
      '평가 작업을 처리하던 서버가 다시 시작돼 평가가 중단됐어요.',
    ],
    ['timeout', '제한 시간이 지나 평가가 중단됐어요.'],
    ['run_timeout', '제한 시간이 지나 평가가 중단됐어요.'],
    ['evaluation_interrupted', '평가가 중단됐어요. 다시 실행하려면 견적을 확인해 주세요.'],
    [
      'provider_unknown',
      '이 기록에서는 모델 호출 비용을 확인할 수 없어요. 같은 요청을 다시 보내지 않았어요.',
    ],
    ['runner failed before grading', '평가를 완료하지 못했어요. 평가 기록을 확인해 주세요.'],
    ['provider_unknown: private exception', '평가를 완료하지 못했어요. 평가 기록을 확인해 주세요.'],
    ['constructor', '평가를 완료하지 못했어요. 평가 기록을 확인해 주세요.'],
  ])('explains %s without displaying the stored exception', (value, expected) => {
    const run = { ...failedRun(), error_message: value }
    render(<SkillEvaluationRunDetail run={run} />)
    expect(screen.getByText('실패 원인')).toBeVisible()
    expect(screen.getByText(expected)).toBeVisible()
    expect(screen.getByText('기록된 케이스 결과가 없습니다.')).toBeVisible()
    expect(screen.queryByText(value)).toBeNull()
    expect(run.error_message).toBe(value)
  })

  it.each([
    [{ model_calls: 1, cost_usd: 0 }, '$0.00'],
    [{ model_calls: 1, measurement_state: 'partial', exact_cost_usd: '0.00001234' }, '$0.00001234'],
    [{ model_calls: 0, measurement_state: 'not_called' }, null],
  ] as const)('does not imply pending charges for %j', (usage, amount) => {
    const run = {
      ...failedRun(),
      summary: { reason_code: 'provider_unknown' },
      usage: { ...usage, measured: true, tokens_measured: false },
    }
    render(<SkillEvaluationRunDetail run={run} />)
    expect(screen.getByText(/같은 요청을 다시 보내지 않았어요/)).toBeVisible()
    expect(document.body).not.toHaveTextContent(/비용 확인 중|비용을 확인하고|단가 미설정/)
    expect(document.body).not.toHaveTextContent('runner failed before grading')
    if (amount) expect(screen.getByTestId('run-usage-line')).toHaveTextContent(amount)
    else expect(document.body).not.toHaveTextContent('$0')
  })

  it('renders measured token totals when tokens are measured', () => {
    render(
      <SkillEvaluationRunDetail
        run={completedRun({
          measured: true,
          tokens_measured: true,
          model_calls: 6,
          tokens_in: 3000,
          tokens_out: 500,
          cost_usd: 0.02,
        })}
      />,
    )
    const line = screen.getByTestId('run-usage-line')
    expect(line).toHaveTextContent('3,500')
    expect(line).not.toHaveTextContent('미측정')
  })

  it('shows "토큰 미측정" instead of 0 tokens when usage_metadata was absent', () => {
    render(
      <SkillEvaluationRunDetail
        run={completedRun({
          measured: true,
          tokens_measured: false,
          model_calls: 6,
          tokens_in: 0,
          tokens_out: 0,
          cost_usd: null,
        })}
      />,
    )
    const line = screen.getByTestId('run-usage-line')
    expect(line).toHaveTextContent('토큰 미측정')
    expect(line).not.toHaveTextContent('0 토큰')
  })
})

it('separates paired lift, first-attempt intervals and per-answer checks', () => {
  render(
    <SkillEvaluationRunDetail
      run={{
        ...completedRun(null),
        benchmark: {
          status: 'insufficient',
          requested: 6,
          valid: 5,
          lift: 0.2,
          interval: [-0.1, 0.4],
          uncertain: true,
          wilson: [
            [0.35, 0.95],
            [0.2, 0.8],
          ],
        },
        case_results: [
          {
            case_index: 0,
            with_skill_checks: [
              [true, null],
              [false, null],
            ],
            without_skill_checks: [
              [false, null],
              [true, null],
            ],
          },
        ],
      }}
    />,
  )
  expect(screen.getByText('통과율 차이의 95% 구간 −10.0~40.0%p')).toBeInTheDocument()
  expect(
    screen.getByText('첫 시도 통과율의 95% 구간 · 스킬 사용 35.0~95.0% · 미사용 20.0~80.0%'),
  ).toBeInTheDocument()
  expect(screen.getByText('스킬 사용 1회차 · 검사 1 통과 · 검사 2 미측정')).toBeInTheDocument()
  expect(screen.getByText('스킬 미사용 1회차 · 검사 1 실패 · 검사 2 미측정')).toBeInTheDocument()
  expect(screen.getByText('스킬 사용 2회차 · 검사 1 실패 · 검사 2 미측정')).toBeInTheDocument()
})

it('shows missing pairs even if no lift can be calculated', () => {
  render(
    <SkillEvaluationRunDetail
      run={{ ...completedRun(null), benchmark: { status: 'unavailable', valid: 0, requested: 3 } }}
    />,
  )
  expect(screen.getByText('유효 0쌍 / 요청 3쌍')).toBeInTheDocument()
})
