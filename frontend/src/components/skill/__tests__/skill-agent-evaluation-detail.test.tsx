import { act } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { skillEvaluationKeys } from '@/lib/hooks/use-skill-evaluations'
import { SESSION_QUERY_KEY } from '@/lib/auth/session'
import { server } from '../../../../tests/setup'
import { screen, waitFor, within } from '../../../../tests/test-utils'
import {
  agentRun,
  base,
  evaluationSet,
  english,
  fail,
  messages,
  openTab,
  prepare,
  runs,
  scope,
  trial,
  withRuns,
} from './agent-evaluation-fixtures'

vi.mock('../skill-feedback-card', () => ({ SkillFeedbackCard: () => null }))
vi.mock('../skill-usage-summary-card', () => ({ SkillUsageSummaryCard: () => null }))

const trials = runs + '/run/trials'
const record = trials + '/trial'
const feedback = runs + '/run/case-feedback'
const a = messages.agent
const recordButton = () => screen.getByTestId('trial-record-trial')
const agentDetail = () => screen.getByTestId('agent-run-detail')
const pendingCall = {
  ko: '모델 호출 비용을 확인하고 있어요. 같은 요청을 다시 보내지 않았어요.',
  en: 'We are checking the cost of this model call. We did not send the request again.',
}
const example = {
  ...trial(),
  record: {
    schema_version: 'ATIF-v1.2',
    steps: [
      { step_id: 1, source: 'user', message: '<b>sample input</b>' },
      {
        step_id: 2,
        source: 'agent',
        message: '',
        tool_calls: [
          {
            tool_call_id: 'c1',
            function_name: 'execute',
            arguments: { command: 'python scripts/report.py' },
          },
        ],
        observation: { results: [{ source_call_id: 'c1', content: 'saved report.csv' }] },
      },
      { step_id: 3, source: 'agent', message: '[report](https://example.invalid/report.csv)' },
    ],
  },
  files: [{ name: 'report.csv', size_bytes: 20, sha256: 'example-digest' }],
  grade: {
    reason: 'Requested file exists.',
    goal_met: 1,
    criteria: { ACTION_CORRECT: true, FORMAT_FOLLOWED: false },
  },
}

describe('actual evaluation results', () => {
  beforeEach(() => {
    prepare()
    withRuns([agentRun()])
    server.use(http.get(trials, () => HttpResponse.json([trial()])))
  })

  it('opens agent-only history, prioritizes failures and shows valid pairs without treating nulls as zero', async () => {
    withRuns([
      agentRun({
        unmeasured_trials: 1,
        benchmark: { requested: 2, valid: 1, with_rate: 0.5, without_rate: 0, lift: 0.5 },
      }),
    ])
    server.use(
      http.get(trials, () =>
        HttpResponse.json([
          trial(),
          trial({
            id: 'missing',
            status: 'unmeasured',
            passed: null,
            case_index: 7,
            reason_code: 'provider_unknown',
            scores: null,
            goal_met: null,
            checks: null,
            tokens_in: null,
            tokens_out: null,
            cost_usd: null,
            model_calls: null,
            command_count: null,
            duration_ms: null,
            record_status: 'unavailable',
          }),
          trial({
            id: 'failed',
            case_index: 7,
            reason_code: 'unsafe',
            status: 'failed',
            passed: false,
          }),
        ]),
      ),
    )
    openTab()
    const row = await screen.findByTestId('trial-trial')
    const detail = agentDetail()
    expect(detail).toHaveTextContent('4회 중 4회 완료')
    expect(detail).toHaveTextContent('판정할 수 없는 시행 1회')
    expect(detail).toHaveTextContent('2쌍 중 1쌍만 비교할 수 있어요.')
    expect(detail).toHaveTextContent(a.sampleSmall)
    expect(detail).toHaveTextContent(a.difference)
    expect(detail).toHaveTextContent('$0.17745000')
    expect(detail).toHaveTextContent('모델 호출 11회')
    expect(detail).toHaveTextContent('토큰 48550개')
    expect(detail).toHaveTextContent(a.timing)
    expect(detail).toHaveTextContent(a.failures.unsafe)
    expect(within(detail).getAllByTestId(/^trial-(?:trial|failed|missing)$/)[0]).toHaveAttribute(
      'data-testid',
      'trial-failed',
    )
    expect(row).toHaveTextContent('사례 3 · 1회차')
    expect(row).toHaveTextContent('검사 2 · 적용 제외')
    expect(row).toHaveTextContent('0.975')
    expect(row).toHaveTextContent('42초')
    const missing = screen.getByTestId('trial-missing')
    expect(missing).toHaveTextContent(a.failures.provider_unknown)
    expect(missing).not.toHaveTextContent(/0초|0회|토큰 0|목표 달성|안전 0|\\$0/)
    expect(row).toHaveTextContent(a.scores.error_recovery)
    expect(row).toHaveTextContent(a.scores.activation)
  })

  it('uses the latest server revision time including seconds for trial updates', async () => {
    const updated = '2026-12-26T03:17:58Z'
    withRuns([agentRun({ created_at: '2026-12-26T03:17:00Z', updated_at: updated })])
    openTab()
    const detail = await screen.findByTestId('agent-run-detail')
    const time = within(detail).getByTestId('agent-run-updated-at')
    expect(time).toHaveAttribute('datetime', updated)
    expect(time).toHaveTextContent(/최근 업데이트.*12:17:58/)
    expect(await screen.findByTestId('evaluation-history-run')).toHaveTextContent(
      /최근 업데이트.*12:17:58/,
    )
  })

  it('does not turn missing verdicts into zero scores or successful checks', async () => {
    const missing = trial({
      status: 'unmeasured',
      reason_code: 'evidence_missing',
      passed: null,
      scores: null,
      checks: null,
      goal_met: null,
      model_calls: null,
      tokens_in: null,
      tokens_out: null,
      cost_usd: null,
      duration_ms: null,
      command_count: null,
      record_status: 'unavailable',
    })
    withRuns([
      agentRun({
        case_indexes: [2],
        max_trials: 1,
        completed_trials: 1,
        unmeasured_trials: 1,
        summary: { passed_count: 0, failed_count: 0, pass_rate: null },
        usage: { measured: false, tokens_measured: false },
        benchmark: null,
        case_results: [],
      }),
    ])
    server.use(http.get(trials, () => HttpResponse.json([missing])))
    openTab()
    const row = await screen.findByTestId('trial-trial')
    expect(agentDetail()).toHaveTextContent(a.noVerdict)
    expect(row).toHaveTextContent(a.failures.evidence_missing)
    expect(agentDetail()).toHaveTextContent(a.costPending)
    expect(agentDetail()).toHaveTextContent(a.tokensUnavailable)
    expect(agentDetail()).not.toHaveTextContent(/0%|0초|토큰 0|모델 호출 0|안전 0|\$0/)
    expect(screen.queryByTestId('skill-benchmark-panel')).not.toBeInTheDocument()
  })

  it('displays exact totals including grading, a single valid pair and singular trial usage in English', async () => {
    const results = [
      trial({
        id: '1',
        model_calls: 1,
        command_count: 1,
        tokens_in: 7800,
        tokens_out: 200,
        cost_usd: '0.03892001',
      }),
      trial({
        id: '2',
        arm: 'without_skill',
        model_calls: 3,
        command_count: 0,
        tokens_in: 10900,
        tokens_out: 310,
        cost_usd: '0.05679999',
        passed: false,
        goal_met: 0,
      }),
    ]
    withRuns([
      agentRun({
        case_indexes: [2],
        max_trials: 2,
        completed_trials: 2,
        unmeasured_trials: 0,
        summary: {
          passed_count: 1,
          failed_count: 0,
          pass_rate: 1,
          without_skill: { passed_count: 0, failed_count: 1, pass_rate: 0 },
        },
        case_results: [{ case_index: 2, with_skill_pass_rate: 1, without_skill_pass_rate: 0 }],
        benchmark: { requested: 1, valid: 1, with_rate: 1, without_rate: 0, lift: 1 },
        usage: {
          measured: true,
          tokens_measured: true,
          model_calls: 4,
          tokens_in: 18700,
          tokens_out: 510,
          exact_cost_usd: '0.09572000',
        },
      }),
    ])
    server.use(http.get(trials, () => HttpResponse.json(results)))
    openTab({ locale: 'en' })
    const first = await screen.findByTestId('trial-1')
    expect(first).toHaveTextContent('1 command · 1 model call · 8,000 tokens · Cost $0.03892001')
    expect(screen.getByTestId('trial-2')).toHaveTextContent(
      '0 commands · 3 model calls · 11,210 tokens · Cost $0.05679999',
    )
    expect(agentDetail()).toHaveTextContent('4 model calls · 19,210 tokens · Cost $0.09572000')
    expect(agentDetail()).toHaveTextContent('1 valid pair out of 1 requested')
    expect(agentDetail()).not.toHaveTextContent(/1 commands|1 model calls|1 valid pairs/)
  })

  it('uses the singular for one ungraded trial and English update times', async () => {
    withRuns([
      agentRun({
        case_indexes: [2],
        max_trials: 1,
        completed_trials: 1,
        unmeasured_trials: 1,
        updated_at: '2026-12-26T03:17:58Z',
        summary: { passed_count: 0, failed_count: 0, pass_rate: null },
        benchmark: null,
        case_results: [],
      }),
    ])
    server.use(
      http.get(trials, () =>
        HttpResponse.json([
          trial({ passed: null, status: 'unmeasured', reason_code: 'provider_unknown' }),
        ]),
      ),
    )
    openTab({ locale: 'en' })
    const detail = await screen.findByTestId('agent-run-detail')
    expect(detail).toHaveTextContent('1 of 1 trial finished')
    expect(detail).toHaveTextContent('1 trial could not be graded')
    expect(detail).toHaveTextContent(/Last updated.*12:17:58/)
    expect(detail).not.toHaveTextContent('1 trials')
  })

  it('shows the known portion of a partial settlement without claiming any missing amounts are zero', async () => {
    withRuns([
      agentRun({
        status: 'failed',
        reason_code: 'provider_unknown',
        usage: {
          measured: false,
          tokens_measured: false,
          measurement_state: 'partial',
          model_calls: null,
          tokens_in: null,
          tokens_out: null,
          known_model_calls: 2,
          known_tokens_in: 1200,
          known_tokens_out: 150,
          known_cost_usd: 0.00001234,
          cost_usd: null,
          exact_cost_usd: null,
        },
      }),
    ])
    openTab()
    const detail = await screen.findByTestId('agent-run-detail')
    expect(detail).toHaveTextContent('채점 포함 · 확인된 사용량')
    expect(detail).toHaveTextContent('모델 호출 2회 · 토큰 1350개 · 비용 $0.00001234')
    expect(detail).toHaveTextContent(a.costPending)
    expect(await screen.findByTestId('evaluation-history-run')).toHaveTextContent(pendingCall.ko)
    expect(within(detail).getByRole('alert')).toHaveTextContent(pendingCall.ko)
    expect(detail).not.toHaveTextContent(a.usage)
    expect(detail).not.toHaveTextContent(/모델 호출 0회|토큰 0개|비용 \$0\.00000000/)
  })

  it.each([
    [
      'ko',
      'cached history',
      '모델 호출 3회 · 토큰 1210개 · 비용 $0.12345000',
      '평가 당시 모델 호출 결과를 확인할 수 없어',
    ],
    [
      'en',
      'another run',
      '3 model calls · 1,210 tokens · Cost $0.12345000',
      'We could not confirm the result of the model call during evaluation',
    ],
  ] as const)(
    'shows a late receipt in %s after reopening a run from %s',
    async (locale, from, total, reason) => {
      const t = locale === 'ko' ? messages : english
      const pending = agentRun({
        status: 'failed',
        reason_code: 'provider_unknown',
        usage: { measurement_state: 'unknown', measured: false, tokens_measured: false },
        unmeasured_trials: 1,
        max_trials: 1,
        completed_trials: 1,
        case_indexes: [2],
        case_results: [],
        summary: null,
        benchmark: null,
      })
      const agent = [pending, agentRun({ id: 'prior', created_at: '2020-01-01T00:00:00Z' })]
      withRuns(agent)
      server.use(
        http.get(trials, () =>
          HttpResponse.json([
            trial({
              status: 'unmeasured',
              passed: null,
              reason_code: 'provider_unknown',
              cost_usd: null,
              tokens_in: null,
              tokens_out: null,
              model_calls: null,
              goal_met: null,
              scores: null,
            }),
          ]),
        ),
      )
      const { client, user } = openTab({ locale })
      const key = skillEvaluationKeys.runs(scope, 'skill', 'set', 'agent')
      client.setQueryDefaults(key, { staleTime: 30_000 })
      expect(await screen.findByTestId('evaluation-history-run')).toHaveTextContent(
        pendingCall[locale],
      )
      expect(within(agentDetail()).getByRole('alert')).toHaveTextContent(pendingCall[locale])
      expect(await screen.findByTestId('trial-trial')).toHaveTextContent(pendingCall[locale])
      expect(agentDetail()).toHaveTextContent(t.agent.costPending)
      if (from === 'cached history') {
        await user.click(screen.getByTestId('history-kind-answer'))
        await screen.findByText(t.noRunHistory)
        await waitFor(() => expect(client.getQueryData(key)).toBeUndefined())
        client.setQueryData(key, [...agent])
      } else {
        await user.click(screen.getByTestId('evaluation-history-prior'))
        expect(agentDetail()).toHaveAttribute('data-run-id', 'prior')
      }
      agent[0] = {
        ...pending,
        usage: {
          measured: true,
          tokens_measured: true,
          measurement_state: 'complete',
          model_calls: 3,
          tokens_in: 900,
          tokens_out: 310,
          exact_cost_usd: '0.12345000',
        },
      }
      await user.click(
        screen.getByTestId(
          from === 'cached history' ? 'history-kind-agent' : 'evaluation-history-run',
        ),
      )
      await waitFor(() => expect(agentDetail()).toHaveTextContent(total))
      expect(agentDetail()).not.toHaveTextContent(t.agent.costPending)
      expect(document.body).not.toHaveTextContent(pendingCall[locale])
      expect(agentDetail()).toHaveAttribute('data-status', 'failed')
      expect(agentDetail()).toHaveTextContent(reason)
      expect(screen.getByTestId('evaluation-history-run')).toHaveTextContent(reason)
      expect(await screen.findByTestId('trial-trial')).toHaveTextContent(
        t.agent.trialStatus.unmeasured,
      )
    },
  )

  it('reads a corrected total when returning to a previously settled run', async () => {
    const original = agentRun()
    const agent = [
      { ...original, usage: { ...original.usage, measurement_state: 'complete' as const } },
      agentRun({ id: 'prior', created_at: '2020-01-01T00:00:00Z' }),
    ]
    withRuns(agent)
    const { client, user } = openTab()
    await screen.findByTestId('evaluation-history-run')
    expect(agentDetail()).toHaveTextContent('$0.17745000')
    await user.click(screen.getByTestId('evaluation-history-prior'))
    const history = skillEvaluationKeys.runs(scope, 'skill', 'set', 'agent')
    await waitFor(() => expect(client.getQueryState(history)?.fetchStatus).toBe('idle'))
    agent[0] = { ...agent[0], usage: { ...agent[0].usage, exact_cost_usd: '0.12745000' } }
    await user.click(screen.getByTestId('evaluation-history-run'))
    await waitFor(() => expect(agentDetail()).toHaveTextContent('$0.12745000'))
    expect(agentDetail()).not.toHaveTextContent('$0.17745000')
  })

  it.each([
    ['loaded', 'new'],
    ['in flight', 'new'],
    ['loaded', 'corrected'],
  ] as const)(
    'syncs the selected final trial and its %s record for a %s receipt when another run keeps history live',
    async (detail, receipt) => {
      const corrected = receipt === 'corrected'
      const usage = {
        measurement_state: 'complete',
        measured: true,
        model_calls: 3,
        tokens_in: 210,
        tokens_out: 80,
        exact_cost_usd: '0.01678000',
      } as const
      const earlier = agentRun({
        created_at: '2026-12-20T00:00:00Z',
        status: 'failed',
        reason_code: 'provider_unknown',
        usage: corrected
          ? { ...usage, exact_cost_usd: '0.00733000' }
          : { measurement_state: 'unknown', measured: false },
      })
      const agent = [agentRun({ id: 'active', status: 'running', completed_at: null }), earlier]
      withRuns(agent)
      const pending = trial({
        status: 'unmeasured',
        passed: null,
        reason_code: 'provider_unknown',
        model_calls: corrected ? 2 : null,
        tokens_in: corrected ? 150 : null,
        tokens_out: corrected ? 60 : null,
        cost_usd: corrected ? '0.00400000' : null,
      })
      const closed = {
        ...pending,
        id: 'closed',
        case_index: 7,
        cost_usd: corrected ? '0.00333000' : null,
      }
      const old = Promise.withResolvers<Response>()
      const opened = Promise.withResolvers<AbortSignal>()
      let readClosed = false
      server.use(
        http.get(trials, () => HttpResponse.json([pending, closed])),
        http.get(trials + '/closed', () => {
          readClosed = true
          return fail(403)
        }),
        http.get(record, ({ request }) => {
          opened.resolve(request.signal)
          return detail === 'loaded' ? HttpResponse.json({ ...example, ...pending }) : old.promise
        }),
      )
      const { user, client } = openTab()
      await user.click(await screen.findByTestId('evaluation-history-run'))
      const row = await screen.findByTestId('trial-trial')
      if (corrected) expect(row).toHaveTextContent('$0.00400000')
      else expect(row).not.toHaveTextContent('$')
      await user.click(recordButton())
      const signal = await opened.promise
      if (detail === 'loaded') await screen.findByText('Requested file exists.')
      const settled = {
        ...pending,
        model_calls: 2,
        tokens_in: 150,
        tokens_out: 60,
        cost_usd: '0.01345000',
      }
      agent[1] = { ...earlier, usage }
      server.use(
        http.get(trials, () => HttpResponse.json([settled, { ...closed, cost_usd: '0.00333000' }])),
        http.get(record, () => HttpResponse.json({ ...example, ...settled })),
      )
      const history = skillEvaluationKeys.runs(scope, 'skill', 'set', 'agent')
      const poll = () =>
        act(async () => {
          await client.refetchQueries({ queryKey: history, exact: true })
        })
      await poll()
      await waitFor(() => expect(agentDetail()).toHaveTextContent('비용 $0.01678000'))
      if (detail === 'in flight') {
        await act(async () => old.resolve(HttpResponse.json({ ...example, ...pending })))
        expect(signal.aborted).toBe(true)
      }
      await waitFor(() =>
        expect(row).toHaveTextContent('모델 호출 2회 · 토큰 210개 · 비용 $0.01345000'),
      )
      expect(recordButton()).toHaveAttribute('aria-expanded', 'true')
      expect(await screen.findByText('Requested file exists.')).toBeVisible()
      const key = skillEvaluationKeys.trial(scope, earlier, 'trial')
      await waitFor(() => expect(client.getQueryData(key)).toMatchObject(settled))
      expect(readClosed).toBe(false)
      server.use(
        http.get(trials, () => fail(403)),
        http.get(record, () => fail(403)),
      )
      agent[0] = { ...agent[0], status: 'grading' }
      agent[1] = { ...agent[1], updated_at: '2026-12-28T00:00:00Z' }
      await poll()
      await waitFor(() =>
        expect(screen.getByTestId('evaluation-history-active')).toHaveTextContent(
          messages.status.grading,
        ),
      )
      await waitFor(() => expect(client.isFetching({ queryKey: history })).toBe(0))
      expect(client.getQueryState(key)?.status).toBe('success')
      expect(agentDetail()).toHaveAttribute('data-status', 'failed')
      expect(screen.getByTestId('trial-trial')).toHaveTextContent('$0.01345000')
      expect(recordButton()).toHaveAttribute('aria-expanded', 'true')
      expect(screen.getByText('Requested file exists.')).toBeVisible()
    },
  )

  it('uses the stored case index for feedback without creating comparison bars for zero pairs', async () => {
    withRuns([
      agentRun({
        benchmark: { requested: 2, valid: 0, with_rate: null, without_rate: null, lift: null },
      }),
    ])
    let stored: unknown
    server.use(
      http.put(feedback, async ({ request }) => {
        stored = await request.json()
        return HttpResponse.json({ case_index: 7, run_id: 'run', verdict: 'agree' })
      }),
      http.get(feedback, () =>
        HttpResponse.json(stored ? [{ case_index: 7, run_id: 'run', verdict: 'agree' }] : []),
      ),
    )
    const { user } = openTab()
    const vote = await screen.findByTestId('case-feedback-agree-7')
    expect(screen.queryByTestId('case-feedback-agree-1')).not.toBeInTheDocument()
    expect(screen.queryByTestId('skill-benchmark-panel')).not.toBeInTheDocument()
    expect(agentDetail()).toHaveTextContent('2쌍 모두 한쪽 이상의 판정이 없어 비교할 수 없어요.')
    await user.click(vote)
    await waitFor(() => expect(vote).toHaveAttribute('aria-pressed', 'true'))
    expect(stored).toEqual({ case_index: 7, verdict: 'agree', comment: null })
  })

  it('shows no comparison or baseline bars for a stored negative-only request even when comparison was requested', async () => {
    withRuns([
      agentRun({
        case_indexes: [5],
        baseline_comparison: true,
        max_trials: 1,
        completed_trials: 1,
        summary: {
          passed_count: 1,
          failed_count: 0,
          pass_rate: 1,
          without_skill: { passed_count: 0, failed_count: 0, pass_rate: null },
        },
        benchmark: {
          requested: 0,
          valid: 0,
          missing: 0,
          negative_count: 1,
          uses_baseline_comparison: false,
          with_rate: null,
          without_rate: null,
          lift: null,
        },
        case_results: [{ case_index: 5, with_skill_pass_rate: 1, without_skill_pass_rate: null }],
      }),
    ])
    server.use(http.get(trials, () => HttpResponse.json([trial({ case_index: 5 })])))
    openTab()
    await screen.findByTestId('trial-trial')
    expect(agentDetail()).toHaveTextContent(
      '스킬을 쓰지 않아야 하는 사례 1개는 비교에서 제외했어요.',
    )
    expect(agentDetail()).toHaveTextContent('사례 6')
    expect(agentDetail()).not.toHaveTextContent(a.without_skill)
    expect(agentDetail()).not.toHaveTextContent('0쌍')
    expect(screen.queryByTestId('skill-benchmark-panel')).not.toBeInTheDocument()
    expect(screen.queryByTestId('skill-benchmark-bars')).not.toBeInTheDocument()
    expect(agentDetail()).not.toHaveTextContent(a.sampleSmall)
  })

  it('separates the observed baseline, missing pairs and negative cases and limits votes to evaluated rows', async () => {
    withRuns([
      agentRun({
        case_indexes: [2, 5, 7],
        benchmark: {
          requested: 2,
          valid: 1,
          missing: 1,
          negative_count: 1,
          status: 'insufficient',
          with_rate: 1,
          without_rate: 0,
          lift: 1,
        },
        summary: {
          passed_count: 2,
          failed_count: 1,
          pass_rate: 2 / 3,
          without_skill: { passed_count: 0, failed_count: 1, pass_rate: 0 },
        },
        case_results: [
          { case_index: 2, with_skill_pass_rate: 1, without_skill_pass_rate: 0 },
          { case_index: 5, with_skill_pass_rate: 1 },
        ],
      }),
    ])
    openTab()
    const detail = await screen.findByTestId('agent-run-detail')
    expect(detail).toHaveTextContent('스킬 사용 가능 · 통과 2회 · 실패 1회')
    expect(detail).toHaveTextContent('스킬 없이 · 통과 0회 · 실패 1회')
    expect(detail).toHaveTextContent('스킬 사용 가능 · 통과율 66.7%')
    expect(detail).toHaveTextContent('스킬을 쓰지 않아야 하는 사례 1개는 비교에서 제외했어요.')
    expect(detail).toHaveTextContent('판정 누락으로 비교에서 제외한 사례 1쌍')
    expect(screen.queryByTestId('case-feedback-agree-7')).not.toBeInTheDocument()
    expect(screen.getByTestId('case-feedback-agree-5')).toBeInTheDocument()
  })

  it('loads only expanded records and clears their text and data when the reader closes them', async () => {
    let opened = false
    server.use(
      http.get(record, () => {
        opened = true
        return HttpResponse.json(example)
      }),
    )
    const { client, user } = openTab()
    await screen.findByTestId('trial-trial')
    expect(opened).toBe(false)
    await user.click(recordButton())
    expect(await screen.findByText('Requested file exists.')).toBeInTheDocument()
    expect(screen.getByText('<b>sample input</b>')).toBeInTheDocument()
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
    expect(agentDetail()).toHaveTextContent('saved report.csv')
    expect(agentDetail()).toHaveTextContent('python scripts/report.py')
    expect(agentDetail()).toHaveTextContent('report.csv · 20바이트')
    expect(agentDetail()).toHaveTextContent('example-digest')
    expect(agentDetail()).toHaveTextContent('실패 · 형식 준수')
    await user.click(recordButton())
    expect(screen.queryByText('Requested file exists.')).not.toBeInTheDocument()
    const key = skillEvaluationKeys.trial(scope, agentRun(), 'trial')
    await waitFor(() => expect(client.getQueryData(key)).toBeUndefined())
  })

  it.each(['close', 'permission', 'organization', 'tenant', 'account'] as const)(
    'cancels in-flight detail on %s and ignores delayed data',
    async (action) => {
      const ready = Promise.withResolvers<AbortSignal>()
      const done = Promise.withResolvers<Response>()
      server.use(
        http.get(record, ({ request }) => {
          ready.resolve(request.signal)
          return done.promise
        }),
      )
      const view = openTab()
      await screen.findByTestId('trial-trial')
      await view.user.click(recordButton())
      const signal = await ready.promise
      if (action === 'close') await view.user.click(recordButton())
      if (action === 'permission') view.change(false)
      if (action === 'tenant')
        act(() => {
          view.switchTenant()
        })
      if (action === 'organization')
        act(() => {
          view.switchOrganization()
        })
      if (action === 'account')
        act(() => {
          view.client.setQueryData(SESSION_QUERY_KEY, { id: 'another' })
        })
      await waitFor(() => expect(signal.aborted).toBe(true))
      await act(async () => done.resolve(HttpResponse.json(example)))
      await waitFor(() =>
        expect(screen.queryByText('Requested file exists.')).not.toBeInTheDocument(),
      )
      expect(
        view.client.getQueryData(skillEvaluationKeys.trial(scope, agentRun(), 'trial')),
      ).toBeUndefined()
      if (action === 'permission') {
        await screen.findByTestId('trial-trial')
        expect(screen.queryByTestId('trial-record-trial')).not.toBeInTheDocument()
        expect(screen.queryByTestId('case-feedback-agree-7')).not.toBeInTheDocument()
      }
    },
  )

  it('preserves scores after the 30 day retention window without requesting a record', async () => {
    withRuns([agentRun({ completed_at: '2000-01-01T00:00:00Z' })])
    let opened = false
    server.use(
      http.get(record, () => {
        opened = true
        return HttpResponse.json(example)
      }),
    )
    openTab()
    expect(await screen.findByTestId('trial-trial')).toHaveTextContent('0.975')
    expect(screen.getByText(a.expired)).toBeInTheDocument()
    expect(screen.queryByTestId('trial-record-trial')).not.toBeInTheDocument()
    expect(opened).toBe(false)
  })

  it('does not expose a record when it expires between list and expand', async () => {
    server.use(http.get(record, () => HttpResponse.json({ ...example, record_status: 'expired' })))
    const { user } = openTab()
    await screen.findByTestId('trial-trial')
    await user.click(recordButton())
    expect(await screen.findByText(a.expired)).toBeInTheDocument()
    expect(agentDetail()).not.toHaveTextContent('example-digest')
  })

  it('drops detail on denied history refresh and allows retry without reopening the old record', async () => {
    server.use(http.get(record, () => HttpResponse.json(example)))
    const { client, user } = openTab()
    await screen.findByTestId('trial-trial')
    await user.click(recordButton())
    await screen.findByText('Requested file exists.')
    server.use(http.get(runs, () => fail(403)))
    await act(async () => {
      await client.invalidateQueries({
        queryKey: skillEvaluationKeys.runs(scope, 'skill', 'set', 'agent'),
        exact: true,
      })
    })
    expect(await screen.findByText(a.accessLost)).toBeInTheDocument()
    expect(screen.queryByText('Requested file exists.')).not.toBeInTheDocument()
    withRuns([agentRun()])
    await user.click(screen.getByRole('button', { name: a.reload }))
    await screen.findByTestId('trial-trial')
    expect(recordButton()).toHaveAttribute('aria-expanded', 'false')
  })

  it('restores the selected run across method changes and reload, with localized failures in history and detail', async () => {
    const old = agentRun({
      id: 'older',
      status: 'failed',
      reason_code: 'skill_held',
      created_at: '2020-01-01T00:00:00Z',
    })
    withRuns([agentRun(), old], [agentRun({ id: 'answer', kind: 'answer', status: 'cancelled' })])
    const view = openTab()
    await view.user.click(await screen.findByTestId('history-kind-agent'))
    await view.user.click(await screen.findByTestId('evaluation-history-older'))
    expect(agentDetail()).toHaveAttribute('data-run-id', 'older')
    expect(agentDetail()).toHaveTextContent(a.failures.skill_held)
    expect(screen.getByTestId('evaluation-history-older')).toHaveTextContent(a.failures.skill_held)
    await view.user.click(screen.getByTestId('history-kind-answer'))
    await screen.findByTestId('evaluation-history-answer')
    await view.user.click(screen.getByTestId('history-kind-agent'))
    await waitFor(() => expect(agentDetail()).toHaveAttribute('data-run-id', 'older'))
    view.unmount()
    openTab({ locale: 'en' })
    await waitFor(() => expect(agentDetail()).toHaveAttribute('data-run-id', 'older'))
    expect(agentDetail()).not.toHaveTextContent(a.failures.skill_held)
    expect(screen.getByTestId('evaluation-history-older')).toHaveTextContent(/inspection/i)
    expect(agentDetail()).toHaveTextContent(/inspection/i)
  })

  it('keeps the chosen skill run when a language refresh replaces the current history entry', async () => {
    const previous = agentRun({ id: 'older', created_at: '2020-01-01T00:00:00Z' })
    withRuns([agentRun(), previous], [agentRun({ id: 'answer', kind: 'answer' })])
    const view = openTab()
    await view.user.click(await screen.findByTestId('history-kind-agent'))
    await view.user.click(await screen.findByTestId('evaluation-history-older'))
    await waitFor(() => expect(agentDetail()).toHaveAttribute('data-run-id', 'older'))
    const url = window.location.href
    const entries = window.history.length
    window.history.replaceState({ route: 'updated' }, '')
    view.changeLanguage('en')
    await waitFor(() => expect(agentDetail()).toHaveAttribute('data-run-id', 'older'))
    view.unmount()
    openTab({ locale: 'en' })
    await waitFor(() => expect(agentDetail()).toHaveAttribute('data-run-id', 'older'))
    expect(screen.getByTestId('evaluation-history-older')).toHaveAttribute('aria-pressed', 'true')
    expect(window.history.state.route).toBe('updated')
    expect(window.history.length).toBe(entries)
    expect(window.location.href).toBe(url)
  })

  it('clears all expanded records when an editor loses detail access during a refresh', async () => {
    const other = trial({ id: 'other', case_index: 7 })
    let revoked = false
    server.use(
      http.get(trials, () => HttpResponse.json([trial(), other])),
      http.get(record, () => (revoked ? fail(403) : HttpResponse.json(example))),
      http.get(trials + '/other', () => HttpResponse.json({ ...example, ...other })),
    )
    const { user, client } = openTab()
    await screen.findByTestId('trial-trial')
    await user.click(recordButton())
    await screen.findByText('Requested file exists.')
    await user.click(screen.getByTestId('trial-record-other'))
    await waitFor(() => expect(screen.getAllByText('Requested file exists.')).toHaveLength(2))
    revoked = true
    const key = skillEvaluationKeys.trial(scope, agentRun(), 'trial')
    await act(async () => {
      await client.invalidateQueries({ queryKey: key, exact: true })
    })
    await screen.findByText(a.accessLost)
    await waitFor(() =>
      expect(screen.queryByText('Requested file exists.')).not.toBeInTheDocument(),
    )
    expect(client.getQueryData(key)).toBeUndefined()
    expect(
      client.getQueryData(skillEvaluationKeys.trial(scope, agentRun(), 'other')),
    ).toBeUndefined()
  })

  it('sends cancellation only to the selected running evaluation, even when both kinds run', async () => {
    const agent = [agentRun({ status: 'running', completed_at: null, completed_trials: 2 })]
    const answer = [
      agentRun({ kind: 'answer', id: 'answer', status: 'running', completed_at: null }),
    ]
    withRuns(agent, answer)
    let sent: string | undefined
    server.use(
      http.post(runs + '/:id/cancel', ({ params }) => {
        sent = String(params.id)
        agent[0] = agentRun({ status: 'cancelled' })
        return HttpResponse.json(agent[0])
      }),
    )
    const { user } = openTab()
    await user.click(await screen.findByTestId('history-kind-agent'))
    expect(agentDetail()).toHaveTextContent('4회 중 2회 완료')
    await user.click(screen.getByTestId('cancel-run-run'))
    await waitFor(() => expect(agentDetail()).toHaveAttribute('data-status', 'cancelled'))
    expect(sent).toBe('run')
    await user.click(screen.getByTestId('history-kind-answer'))
    expect(await screen.findByTestId('cancel-run-answer')).toBeEnabled()
    expect(screen.getByTestId('evaluation-history-answer')).toHaveTextContent(
      messages.status.running,
    )
  })
  it('keeps an active skill run and its trial progress after cancelling only the answer run', async () => {
    const agent = agentRun({ status: 'running', completed_at: null, completed_trials: 2 })
    const answer = [
      agentRun({ kind: 'answer', id: 'reply', status: 'running', completed_at: null }),
    ]
    withRuns([agent], answer)
    server.use(
      http.post(runs + '/reply/cancel', () => {
        answer[0] = { ...answer[0], status: 'cancelled', completed_at: new Date().toISOString() }
        return HttpResponse.json(answer[0])
      }),
    )
    const { user } = openTab()
    await user.click(await screen.findByTestId('history-kind-answer'))
    await user.click(await screen.findByTestId('cancel-run-reply'))
    await waitFor(() =>
      expect(screen.getByTestId('evaluation-history-reply')).toHaveTextContent(
        messages.status.cancelled,
      ),
    )
    await user.click(screen.getByTestId('history-kind-agent'))
    expect(await screen.findByTestId('cancel-run-run')).toBeEnabled()
    expect(agentDetail()).toHaveAttribute('data-status', 'running')
    expect(agentDetail()).toHaveTextContent('4회 중 2회 완료')
  })

  it('waits for the run to start and refreshes the final trial state at completion', async () => {
    const queue = [
      agentRun({
        status: 'queued',
        started_at: null,
        completed_at: null,
        completed_trials: 0,
        usage: null,
        benchmark: null,
        summary: null,
        case_results: null,
      }),
    ]
    withRuns(queue)
    let early = false
    server.use(
      http.get(trials, () => {
        early ||= queue[0].status === 'queued'
        return HttpResponse.json([
          queue[0].status === 'completed'
            ? trial()
            : trial({
                status: 'running',
                passed: null,
                goal_met: null,
                record_status: 'unavailable',
                duration_ms: null,
              }),
        ])
      }),
    )
    const { client } = openTab()
    await screen.findByTestId('evaluation-history-run')
    expect(agentDetail()).toHaveTextContent('4회 중 0회 완료')
    expect(screen.queryByTestId('trial-trial')).not.toBeInTheDocument()
    const update = (next: ReturnType<typeof agentRun>) => {
      queue[0] = next
      act(() => {
        client.setQueryData(skillEvaluationKeys.runs(scope, 'skill', 'set', 'agent'), [next])
      })
    }
    update(agentRun({ status: 'running', completed_trials: 0, completed_at: null }))
    expect(await screen.findByTestId('trial-trial')).toHaveTextContent(a.trialStatus.running)
    expect(screen.queryByTestId('trial-record-trial')).not.toBeInTheDocument()
    update(agentRun())
    expect(await screen.findByTestId('trial-record-trial')).toBeInTheDocument()
    expect(screen.getByTestId('trial-trial')).toHaveTextContent(a.trialStatus.passed)
    expect(early).toBe(false)
  })

  it.each([
    ['agent', 'sets', 'ko'],
    ['agent', 'history', 'en'],
    ['answer', 'sets', 'en'],
    ['answer', 'history', 'ko'],
  ] as const)(
    'keeps the %s card and history complete despite a delayed %s response in %s',
    async (kind, late, locale) => {
      const t = locale === 'ko' ? messages : english
      const final = agentRun({
        kind,
        updated_at: '2026-12-26T12:20:01Z',
        completed_at: '2026-12-26T12:20:01Z',
        summary: kind === 'agent' ? { pass_rate: 1 } : null,
        case_results: [],
      })
      const grading = {
        ...final,
        status: 'grading' as const,
        completed_at: null,
        updated_at: '2026-12-26T12:20:00Z',
        summary: null,
      }
      const card = late === 'sets' ? grading : final
      const history = late === 'history' ? grading : final
      server.use(
        http.get(base, () =>
          HttpResponse.json([
            {
              ...evaluationSet,
              latest_agent_run: kind === 'agent' ? card : null,
              latest_run: kind === 'answer' ? card : null,
            },
          ]),
        ),
        http.get(runs, () => HttpResponse.json([history])),
      )
      const { client } = openTab({ locale })
      const list = await screen.findByTestId('evaluation-history-run')
      const set = screen.getByTestId('evaluation-set-set')
      await waitFor(() =>
        expect(
          client.getQueryData(skillEvaluationKeys.runs(scope, 'skill', 'set', kind)),
        ).toBeDefined(),
      )
      expect(list).toHaveTextContent(t.status.completed)
      expect(set).toHaveTextContent(t.status.completed)
      const gradingLabel =
        kind === 'agent' ? t.agent.run + ' · ' + t.status.grading : t.status.grading
      expect(within(set).queryByText(gradingLabel)).not.toBeInTheDocument()
      if (kind === 'agent') expect(agentDetail()).toHaveTextContent(t.status.completed)
      expect(screen.queryByTestId('cancel-run-run')).not.toBeInTheDocument()
      await waitFor(() => expect(within(set).getByTestId(kind + '-estimate')).toBeEnabled())
    },
  )

  it('uses the newer active phase for the matching run without replacing the selected history', async () => {
    const previous = agentRun({ id: 'prior', created_at: '2020-01-01T00:00:00Z' })
    const running = agentRun({
      status: 'running',
      completed_at: null,
      completed_trials: 1,
      updated_at: '2026-12-26T12:20:00Z',
    })
    const grading = {
      ...running,
      status: 'grading' as const,
      updated_at: '2026-12-26T21:20:02+09:00',
    }
    server.use(
      http.get(base, () => HttpResponse.json([{ ...evaluationSet, latest_agent_run: running }])),
      http.get(runs, () => HttpResponse.json([grading, previous])),
    )
    const { user } = openTab()
    await user.click(await screen.findByTestId('evaluation-history-prior'))
    expect(agentDetail()).toHaveAttribute('data-run-id', 'prior')
    expect(screen.getByTestId('evaluation-set-set')).toHaveTextContent(messages.status.grading)
    expect(screen.queryByTestId('cancel-run-run')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: a.latest }))
    expect(agentDetail()).toHaveAttribute('data-run-id', 'run')
    expect(screen.getByTestId('cancel-run-run')).toBeEnabled()
  })

  it('does not cancel a newer evaluation when the reader selected a completed run', async () => {
    const old = agentRun({ id: 'finished', created_at: '2020-01-01T00:00:00Z' })
    withRuns([agentRun({ status: 'running', completed_trials: 1, completed_at: null }), old])
    const { user } = openTab()
    await user.click(await screen.findByTestId('evaluation-history-finished'))
    expect(agentDetail()).toHaveAttribute('data-run-id', 'finished')
    expect(screen.queryByTestId('cancel-run-run')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: a.latest }))
    expect(agentDetail()).toHaveAttribute('data-run-id', 'run')
    expect(screen.getByTestId('cancel-run-run')).toBeEnabled()
  })

  it('never substitutes a different cancellation target when the remembered run disappears', async () => {
    const old = agentRun({ id: 'forgotten', created_at: '2020-01-01T00:00:00Z' })
    withRuns([agentRun({ status: 'running', completed_trials: 1, completed_at: null }), old])
    const { client, user } = openTab()
    await user.click(await screen.findByTestId('evaluation-history-forgotten'))
    withRuns([agentRun({ status: 'running', completed_trials: 1, completed_at: null })])
    await act(async () => {
      await client.invalidateQueries({
        queryKey: skillEvaluationKeys.runs(scope, 'skill', 'set', 'agent'),
        exact: true,
      })
    })
    await screen.findByText(a.unavailableRun)
    expect(screen.queryByTestId('cancel-run-run')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: a.latest })).toBeInTheDocument()
  })

  describe.each(['ko', 'en'] as const)('localized %s failure messages', (locale) => {
    it('explains pending answer costs in history and detail without implying missing pricing', async () => {
      const t = locale === 'ko' ? messages : english
      const answer = agentRun({
        kind: 'answer',
        status: 'failed',
        error_message: 'provider_unknown',
        usage: {
          measured: true,
          measurement_state: 'unknown',
          model_calls: 1,
          tokens_measured: false,
          cost_usd: null,
          known_cost_usd: 0,
        },
      })
      withRuns([], [answer])
      openTab({ locale })
      expect(await screen.findByTestId('evaluation-history-run')).toHaveTextContent(
        pendingCall[locale],
      )
      expect(screen.getByText(pendingCall[locale], { selector: 'p' })).toBeVisible()
      const usage = screen.getByTestId('run-usage-line')
      if (locale === 'en') expect(within(usage).getByText(/^1 model call · /)).toBeVisible()
      expect(usage).toHaveTextContent(t.agent.costPending)
      expect(usage).not.toHaveTextContent(t.usageLine.costUnknown)
      expect(usage).not.toHaveTextContent('$0')
      expect(document.body).not.toHaveTextContent('provider_unknown')
    })

    it('keeps confirmed and outstanding trial costs separate within a partial run', async () => {
      const t = locale === 'ko' ? messages : english
      const unknown = trial({
        status: 'unmeasured',
        passed: null,
        reason_code: 'provider_unknown',
        cost_usd: null,
      })
      withRuns([agentRun({ usage: { measurement_state: 'partial', known_cost_usd: 0 } })])
      server.use(
        http.get(trials, () =>
          HttpResponse.json([
            unknown,
            { ...unknown, id: 'free', case_index: 7, cost_usd: '0.00000000' },
          ]),
        ),
      )
      openTab({ locale })
      expect(await screen.findByTestId('trial-trial')).toHaveTextContent(pendingCall[locale])
      const free = screen.getByTestId('trial-free')
      expect(free).toHaveTextContent(t.agent.failures.provider_unknown)
      expect(free).toHaveTextContent('$0.00000000')
      expect(free).not.toHaveTextContent(pendingCall[locale])
    })

    it('does not claim a charge is pending when the older run has no usage record', async () => {
      withRuns(
        [],
        [
          agentRun({
            kind: 'answer',
            status: 'failed',
            error_message: 'provider_unknown',
            usage: null,
          }),
        ],
      )
      openTab({ locale })
      const reason =
        locale === 'ko'
          ? '이 기록에서는 모델 호출 비용을 확인할 수 없어요. 같은 요청을 다시 보내지 않았어요.'
          : 'This record does not show the cost of the model call. We did not send the request again.'
      expect(await screen.findByTestId('evaluation-history-run')).toHaveTextContent(reason)
      expect(screen.getByText(reason, { selector: 'p' })).toBeVisible()
      expect(document.body).not.toHaveTextContent(pendingCall[locale])
    })

    it.each([
      ['skill_held', 'skill_held'],
      ['interrupted: process restarted', 'restarted'],
      ['timeout', 'timeout'],
      ['run_timeout', 'timeout'],
      ['timeout: evaluation run exceeded 30.0s', 'timeout'],
      ['evaluation_interrupted', 'evaluation_interrupted'],
      ['provider_blocked', 'provider_blocked'],
      ['provider_over_limit', 'provider_over_limit'],
      ['provider_unknown', 'provider_unknown'],
      ['denied', 'denied'],
      ['expired', 'expired'],
      ['provider_stopped', 'provider_stopped'],
      ['unreserved', 'unreserved'],
      ['unknown_price', 'pricing_unavailable'],
      ['unknown_limit', 'pricing_unavailable'],
      ['internal-unregistered: secret exception', 'unknown'],
    ] as const)(
      'explains %s in history, detail and trial rows without leaking raw values',
      async (code, key) => {
        withRuns([agentRun({ status: 'failed', error_message: code })])
        server.use(
          http.get(trials, () =>
            HttpResponse.json([trial({ passed: null, status: 'unmeasured', reason_code: code })]),
          ),
        )
        openTab({ locale })
        const row = await screen.findByTestId('trial-trial')
        const expected = (locale === 'ko' ? messages : english).agent.failures[key]
        expect(screen.getByTestId('evaluation-history-run')).toHaveTextContent(expected)
        expect(within(agentDetail()).getByRole('alert')).toHaveTextContent(expected)
        expect(row).toHaveTextContent(expected)
        expect(document.body).not.toHaveTextContent(code)
      },
    )
  })
})
