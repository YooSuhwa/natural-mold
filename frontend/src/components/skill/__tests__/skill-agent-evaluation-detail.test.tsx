import { act } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { skillEvaluationKeys } from '@/lib/hooks/use-skill-evaluations'
import { SESSION_QUERY_KEY } from '@/lib/auth/session'
import { server } from '../../../../tests/setup'
import { screen, waitFor, within } from '../../../../tests/test-utils'
import {
  agentRun,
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
    expect(agentDetail()).toHaveTextContent(a.criterion.FORMAT_FOLLOWED)
    await user.click(recordButton())
    expect(screen.queryByText('Requested file exists.')).not.toBeInTheDocument()
    const key = skillEvaluationKeys.trial(scope, agentRun(), 'trial')
    await waitFor(() => expect(client.getQueryData(key)).toBeUndefined())
  })

  it.each(['close', 'permission', 'organization', 'account'] as const)(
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

  it.each([
    'provider_blocked',
    'provider_over_limit',
    'provider_unknown',
    'unknown_price',
    'unknown_limit',
  ] as const)('keeps the %s cause readable without showing its raw code', async (code) => {
    withRuns([agentRun({ status: 'failed', reason_code: code })])
    openTab()
    const history = await screen.findByTestId('evaluation-history-run')
    const expected =
      code === 'unknown_limit' || code === 'unknown_price'
        ? a.failures.pricing_unavailable
        : a.failures[code]
    expect(history).toHaveTextContent(expected)
    expect(agentDetail()).toHaveTextContent(expected)
    expect(document.body).not.toHaveTextContent(code)
  })
})
