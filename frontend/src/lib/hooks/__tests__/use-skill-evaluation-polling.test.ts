import { act, renderHook } from '@testing-library/react'
import {
  QueryClient,
  QueryClientProvider,
  notifyManager,
  defaultScheduler,
  useQuery,
} from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { skillEvaluationsApi } from '@/lib/api/skill-evaluations'
import { skillQueryKeys } from '@/lib/query-keys/skills'
import type {
  SkillEvaluationKind,
  SkillEvaluationRun,
  SkillEvaluationTrial,
  SkillLatestEvaluationSummary,
} from '@/lib/types/skill-evaluation'
import {
  useCancelSkillEvaluationRun,
  useInvalidateSkillMetricsOnRunCompletion,
  useSkillEvaluationRuns,
  useSkillEvaluationSets,
  useSkillEvaluationTrials,
} from '../use-skill-evaluations'

vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'account' } }) }))
vi.mock('../use-organizations', () => ({
  useActiveOrganization: () => ({
    activeOrganization: { id: 'organization', tenant_id: 'tenant' },
  }),
}))

const start = '2026-12-26T03:20:10.000Z'
function run(status: SkillEvaluationRun['status'], kind: SkillEvaluationKind): SkillEvaluationRun {
  return {
    id: 'run',
    skill_id: 'skill',
    evaluation_set_id: 'set',
    kind,
    status,
    started_at: status === 'queued' ? null : start,
    created_at: start,
    updated_at: new Date().toISOString(),
  }
}

function row(id: string): SkillEvaluationTrial {
  return {
    id,
    run_id: 'run',
    case_index: 2,
    repeat_index: 0,
    arm: 'with_skill',
    status: 'completed',
    reason_code: null,
    passed: true,
    model_calls: 1,
    tokens_in: 30,
    tokens_out: 40,
    cost_usd: '0.00001000',
    command_count: 1,
    duration_ms: 200,
    created_at: start,
    record_status: 'available',
  }
}

function observe(initial: SkillEvaluationRun['status'], kind: SkillEvaluationKind = 'agent') {
  vi.useFakeTimers({ now: new Date(start) })
  notifyManager.setScheduler(queueMicrotask)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children)
  let state = initial
  const initialRun = run(state, kind)
  vi.spyOn(skillEvaluationsApi, 'listRuns').mockImplementation(
    async (_skill, _set, requested = 'answer') => [run(state, requested)],
  )
  const finalReads: string[] = []
  vi.spyOn(skillEvaluationsApi, 'trials').mockImplementation(async () => {
    const id = state + '-' + new Date().toISOString()
    if (state === 'completed') finalReads.push(id)
    return [row(id)]
  })
  const live = renderHook(
    () => {
      const history = useSkillEvaluationRuns('skill', 'set', kind)
      const current = history.data?.[0] ?? initialRun
      const trials = useSkillEvaluationTrials(current)
      return { current, trial: trials.data?.[0]?.id }
    },
    { wrapper },
  )
  return {
    ...live,
    finalReads,
    update: (status: SkillEvaluationRun['status']) => {
      state = status
    },
    advance: async (ms: number) => {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(ms)
      })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0)
      })
    },
  }
}

describe('skill run refresh under a simulated clock', () => {
  afterEach(() => {
    notifyManager.setScheduler(defaultScheduler)
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('shows no trials while queued, refreshes active history every two seconds and stops at the final trial snapshot', async () => {
    const view = observe('queued')
    await view.advance(0)
    expect(view.result.current.trial).toBeUndefined()
    view.update('running')
    await view.advance(1999)
    expect(view.result.current.current.status).toBe('queued')
    expect(view.result.current.trial).toBeUndefined()
    await view.advance(1)
    expect(view.result.current.current.status).toBe('running')
    expect(view.result.current.trial).toBe('running-2026-12-26T03:20:12.000Z')
    view.update('grading')
    await view.advance(1999)
    expect(view.result.current.current.status).toBe('running')
    expect(view.result.current.trial).toBe('running-2026-12-26T03:20:12.000Z')
    await view.advance(1)
    expect(view.result.current.current.status).toBe('grading')
    expect(view.result.current.trial).toBe('grading-2026-12-26T03:20:14.000Z')
    view.update('completed')
    await view.advance(2000)
    const final = 'completed-2026-12-26T03:20:16.000Z'
    expect(view.result.current.trial).toBe(final)
    view.rerender()
    await view.advance(60_000)
    expect(view.result.current.current.updated_at).toBe('2026-12-26T03:20:16.000Z')
    expect(view.result.current.trial).toBe(final)
    expect(view.finalReads).toEqual([final])
    view.unmount()
  })

  it('refreshes answer history every two seconds through grading and stops without fetching trials', async () => {
    const view = observe('queued', 'answer')
    await view.advance(0)
    for (const [from, to, timestamp] of [
      ['queued', 'running', '2026-12-26T03:20:12.000Z'],
      ['running', 'grading', '2026-12-26T03:20:14.000Z'],
      ['grading', 'completed', '2026-12-26T03:20:16.000Z'],
    ] as const) {
      view.update(to)
      await view.advance(1999)
      expect(view.result.current.current.status).toBe(from)
      await view.advance(1)
      expect(view.result.current.current).toMatchObject({
        kind: 'answer',
        status: to,
        updated_at: timestamp,
      })
      expect(view.result.current.trial).toBeUndefined()
    }
    view.rerender()
    await view.advance(60_000)
    expect(view.result.current.current.updated_at).toBe('2026-12-26T03:20:16.000Z')
    expect(skillEvaluationsApi.trials).not.toHaveBeenCalled()
    view.unmount()
  })

  it('updates the header from server answers as a run advances, never from agent status changes', async () => {
    vi.useFakeTimers({ now: new Date(start) })
    notifyManager.setScheduler(queueMicrotask)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client }, children)
    let answer: SkillEvaluationRun['status'] = 'queued'
    let agent: SkillEvaluationRun['status'] = 'running'
    vi.spyOn(skillEvaluationsApi, 'listSets').mockImplementation(async () => [
      {
        id: 'set',
        skill_id: 'skill',
        name: 'Demo',
        source_kind: 'manual',
        expectations_schema_version: 2,
        evals: [{ input: 'a' }],
        created_at: start,
        updated_at: start,
        latest_run: run(answer, 'answer'),
        latest_agent_run: { ...run(agent, 'agent'), id: 'separate' },
      },
    ])
    const view = renderHook(
      () => {
        const sets = useSkillEvaluationSets('skill')
        useInvalidateSkillMetricsOnRunCompletion('skill', undefined, sets.data)
        const detail = useQuery({
          queryKey: skillQueryKeys.detail('skill'),
          queryFn: async () => ({
            latest_evaluation_summary: {
              status: answer === 'completed' ? 'passed' : answer,
              latest_run_id: 'run',
              evaluation_set_id: 'set',
            },
            readAt: Date.now(),
          }),
        })
        return {
          agent: sets.data?.[0].latest_agent_run?.status,
          answer: sets.data?.[0].latest_run?.status,
          header: detail.data?.latest_evaluation_summary.status,
          readAt: detail.data?.readAt,
        }
      },
      { wrapper },
    )
    const advance = async (ms: number) => {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(ms)
      })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0)
      })
    }
    await advance(0)
    expect(view.result.current.header).toBe('queued')
    const first = view.result.current.readAt
    agent = 'completed'
    await advance(2000)
    expect(view.result.current.agent).toBe('completed')
    expect(view.result.current.readAt).toBe(first)
    answer = 'grading'
    await advance(2000)
    expect(view.result.current.answer).toBe('grading')
    expect(view.result.current.header).toBe('grading')
    answer = 'completed'
    await advance(2000)
    expect(view.result.current.answer).toBe('completed')
    expect(view.result.current.header).toBe('passed')
    const last = view.result.current.readAt
    await advance(60_000)
    expect(view.result.current.readAt).toBe(last)
    view.unmount()
  })

  it.each([
    { end: 'cancelled', server: 'cancelled', lateFirstRead: false },
    { end: 'failed', server: 'failed', lateFirstRead: false },
    { end: 'cancelled', server: 'cancelled', lateFirstRead: true },
    { end: 'completed', server: 'passed', lateFirstRead: false },
    { end: 'completed', server: 'partial', lateFirstRead: true },
    { end: 'completed', server: 'stale', lateFirstRead: false },
  ] as const)(
    'keeps the $server answer badge after a delayed grading response (initial load $lateFirstRead)',
    async ({ end, server, lateFirstRead }) => {
      notifyManager.setScheduler(queueMicrotask)
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      const wrapper = ({ children }: { children: ReactNode }) =>
        createElement(QueryClientProvider, { client }, children)
      const key = skillQueryKeys.detail('skill')
      const detail = (status: SkillLatestEvaluationSummary['status']) => ({
        id: 'skill',
        latest_evaluation_summary: { status, latest_run_id: 'run', evaluation_set_id: 'set' },
        health: status === 'grading' ? { state: 'evaluation_running' } : null,
      })
      if (!lateFirstRead) client.setQueryData(key, detail('grading'))
      const previous = Promise.withResolvers<ReturnType<typeof detail>>()
      const refreshed = Promise.withResolvers<ReturnType<typeof detail>>()
      let response = previous.promise
      vi.spyOn(skillEvaluationsApi, 'listSets').mockResolvedValue([
        {
          id: 'set',
          skill_id: 'skill',
          name: 'Demo',
          source_kind: 'manual',
          expectations_schema_version: 2,
          evals: [{ input: 'a' }],
          created_at: start,
          updated_at: start,
          latest_run: run(end, 'answer'),
        },
      ])
      const view = renderHook(
        () => {
          const sets = useSkillEvaluationSets('skill')
          useInvalidateSkillMetricsOnRunCompletion('skill', undefined, sets.data)
          const current = useQuery({ queryKey: key, queryFn: () => response })
          return {
            listed: sets.data?.[0].latest_run?.status,
            header: current.data?.latest_evaluation_summary.status,
            health: current.data?.health?.state,
            loading: current.isFetching,
          }
        },
        { wrapper },
      )
      response = refreshed.promise
      await act(async () => {})
      expect(view.result.current.listed).toBe(end)
      if (lateFirstRead) await act(async () => previous.resolve(detail('grading')))
      if (end !== 'completed') {
        expect(view.result.current.header).toBe(end)
        expect(view.result.current.health).not.toBe('evaluation_running')
      }
      await act(async () => refreshed.resolve(detail(server)))
      if (!lateFirstRead) await act(async () => previous.resolve(detail('grading')))
      expect(view.result.current.header).toBe(server)
      expect(view.result.current.loading).toBe(false)
      view.unmount()
    },
  )

  it.each([
    { kind: 'answer', id: 'run', set: 'set', status: 'grading', expected: 'cancelled' },
    {
      kind: 'answer',
      id: 'run',
      set: 'set',
      status: 'grading',
      expected: 'grading',
      changed: true,
    },
    { kind: 'agent', id: 'run', set: 'set', status: 'grading', expected: 'grading' },
    { kind: 'answer', id: 'newer', set: 'set', status: 'queued', expected: 'queued' },
    { kind: 'answer', id: 'run', set: 'other', status: 'running', expected: 'running' },
    { kind: 'answer', id: 'run', set: 'set', status: 'stale', expected: 'stale' },
  ] as const)(
    'only cancels a matching active answer in the header ($kind, $id, $set, $status → $expected)',
    async (scenario) => {
      const { kind, id, set, status, expected } = scenario
      const client = new QueryClient()
      const wrapper = ({ children }: { children: ReactNode }) =>
        createElement(QueryClientProvider, { client }, children)
      const key = skillQueryKeys.detail('skill')
      const list = skillQueryKeys.list({ q: 'example' })
      const detail = {
        id: 'skill',
        content_hash: 'changed' in scenario ? 'new-version' : 'version',
        latest_evaluation_summary: { status, latest_run_id: id, evaluation_set_id: set },
        health: { state: 'needs_credentials' },
      }
      client.setQueryData(key, detail)
      client.setQueryData(list, [detail])
      vi.spyOn(skillEvaluationsApi, 'cancelRun').mockResolvedValue({
        ...run('cancelled', kind),
        skill_content_hash: 'version',
      })
      const view = renderHook(() => useCancelSkillEvaluationRun('skill', 'set'), { wrapper })
      await act(async () => {
        await view.result.current.mutateAsync({ runId: 'run', data: {} })
      })
      expect(client.getQueryData(key)).toMatchObject({
        ...detail,
        latest_evaluation_summary: { ...detail.latest_evaluation_summary, status: expected },
      })
      expect(client.getQueryState(list)?.isInvalidated).toBe(kind === 'answer')
      view.unmount()
    },
  )

  it('reads a completed run once when opening a historic evaluation', async () => {
    const view = observe('completed')
    await view.advance(0)
    view.rerender()
    await view.advance(60_000)
    expect(view.result.current.trial).toBe('completed-' + start)
    expect(view.finalReads).toEqual(['completed-' + start])
    view.unmount()
  })
})
