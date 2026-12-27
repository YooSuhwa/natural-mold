import { NextIntlClientProvider } from 'next-intl'
import { describe, expect, it } from 'vitest'

import en from '../../../../messages/en.json'
import { render, screen } from '../../../../tests/test-utils'
import type { SkillEvaluationRun } from '@/lib/types/skill-evaluation'
import { SkillBenchmarkPanel } from '../skill-benchmark-panel'

const run: SkillEvaluationRun = {
  id: 'run',
  skill_id: 'skill',
  evaluation_set_id: 'set',
  created_at: '2026-12-26T00:00:00Z',
  updated_at: '2026-12-26T00:30:00Z',
  status: 'completed',
  benchmark: {
    requested: 2,
    valid: 1,
    status: 'insufficient',
    with_rate: 0,
    without_rate: 0.5,
    lift: -0.5,
    with_skill_pass_rate: 1,
    without_skill_pass_rate: 0,
    pass_rate_delta: 1,
    with_average_tokens: 0,
    without_average_tokens: 1_000.5,
    with_average_duration_ms: 123,
    without_average_duration_ms: 117,
    duration_pairs: 1,
    duration_missing_pairs: 5,
    token_pairs: 2,
    token_missing_pairs: 4,
  },
  summary: { missing_grades: 2, token_delta: 0, duration_delta_ms: -1.5 },
}

describe('SkillBenchmarkPanel paired measurements', () => {
  it('keeps zeroes and separates comparable cases from comparable repeat measurements', () => {
    render(<SkillBenchmarkPanel run={run} />)
    expect(screen.getByTestId('benchmark-measured')).toHaveTextContent('실측')
    const [withSkill, withoutSkill] = screen.getAllByTestId('skill-metric-bar')
    expect(withSkill).toHaveTextContent('스킬 사용0%')
    expect(withSkill.querySelector('[data-usage-metric]')).toHaveStyle({ width: '0%' })
    expect(withoutSkill.querySelector('[data-usage-metric]')).toHaveStyle({ width: '50%' })
    expect(withoutSkill).toHaveTextContent('스킬 없이50%')
    expect(screen.getByText('표본 부족')).toBeInTheDocument()
    expect(screen.getByText('유효 1/2쌍 · 채점 누락 2건')).toBeInTheDocument()
    expect(screen.getByText('통과율 차이 -50%p')).toBeInTheDocument()
    expect(screen.getByText('스킬 사용 · 평균 0토큰')).toBeInTheDocument()
    expect(screen.getByText('스킬 없이 · 평균 1,000.5토큰')).toBeInTheDocument()
    expect(screen.getByText('스킬 사용 · 평균 응답 시간 123ms')).toBeInTheDocument()
    expect(screen.getByText('스킬 없이 · 평균 응답 시간 117ms')).toBeInTheDocument()
    expect(screen.getByText('응답 시간 비교 1쌍 · 누락 5쌍')).toBeInTheDocument()
    expect(screen.getByText('토큰 비교 2쌍 · 누락 4쌍')).toBeInTheDocument()
    expect(screen.getByText('토큰 차이 0')).toBeInTheDocument()
    expect(screen.getByText('응답 시간 차이 -1.5ms')).toBeInTheDocument()
  })

  it('shows both performance measurements without inventing pass-rate pairs for checks-only comparisons', () => {
    render(
      <SkillBenchmarkPanel
        run={{
          ...run,
          summary: { missing_grades: 0, token_delta: 2, duration_delta_ms: -5 },
          benchmark: {
            requested: 0,
            valid: 0,
            status: 'unavailable',
            with_average_duration_ms: 130,
            without_average_duration_ms: 135,
            with_average_tokens: 10,
            without_average_tokens: 8,
            duration_pairs: 1,
            duration_missing_pairs: 0,
            token_pairs: 1,
            token_missing_pairs: 0,
          },
        }}
      />,
    )
    expect(screen.getByText('스킬 사용 · 평균 응답 시간 130ms')).toBeInTheDocument()
    expect(screen.getByText('스킬 없이 · 평균 응답 시간 135ms')).toBeInTheDocument()
    expect(screen.getByText('스킬 없이 · 평균 8토큰')).toBeInTheDocument()
    expect(screen.getByText('토큰 비교 1쌍 · 누락 0쌍')).toBeInTheDocument()
    expect(screen.getByText('토큰 차이 2')).toBeInTheDocument()
    expect(screen.getByText('응답 시간 차이 -5ms')).toBeInTheDocument()
    expect(screen.queryByText(/비교 없이 실행|0\/0|통과율 차이/)).not.toBeInTheDocument()
  })

  it('hides differences when only one arm ran, even if an old delta is present', () => {
    render(
      <SkillBenchmarkPanel
        run={{
          ...run,
          benchmark: {
            valid: 0,
            requested: 0,
            status: 'unavailable',
            with_average_tokens: 88,
            baseline_skipped: true,
            token_delta: 55,
          },
        }}
      />,
    )
    expect(screen.getByText('스킬 사용 · 평균 88토큰')).toBeInTheDocument()
    expect(screen.getByText('비교 없이 실행했어요.')).toBeInTheDocument()
    expect(screen.queryByText(/차이|0\/0|누락 0쌍|응답 시간|스킬 없이/)).not.toBeInTheDocument()
  })

  it('uses the counts of valid time and token pairs independently of missing grades', () => {
    render(
      <NextIntlClientProvider locale="en" messages={en}>
        <SkillBenchmarkPanel
          run={{
            ...run,
            benchmark: {
              requested: 2,
              valid: 0,
              status: 'unavailable',
              token_pairs: 0,
              token_missing_pairs: 6,
              duration_pairs: 3,
              duration_missing_pairs: 3,
            },
          }}
        />
      </NextIntlClientProvider>,
    )
    expect(screen.getByText('0 of 2 valid pairs · 2 missing grades')).toBeInTheDocument()
    expect(screen.getByText('Tokens · 0 pairs compared, 6 missing')).toBeInTheDocument()
    expect(screen.getByText('Latency delta -1.5ms')).toBeInTheDocument()
    expect(screen.queryByText(/Pass-rate delta|Token delta/)).not.toBeInTheDocument()
  })

  it('keeps a zero lift and ignores absent measurements on older paired results', () => {
    render(
      <SkillBenchmarkPanel
        run={{
          ...run,
          benchmark: {
            status: 'similar',
            with_rate: 0.75,
            without_rate: 0.75,
            requested: 5,
            valid: 5,
            lift: 0,
            pass_rate_delta: 0.7,
          },
          summary: null,
        }}
      />,
    )
    expect(screen.getByText('통과율 차이 0%p')).toBeInTheDocument()
    expect(screen.getByText('유효 5쌍 / 요청 5쌍')).toBeInTheDocument()
    expect(screen.queryByText(/채점 누락|응답 시간|토큰/)).not.toBeInTheDocument()
  })
})
