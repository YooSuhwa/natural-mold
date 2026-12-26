import { act, renderHook } from '@testing-library/react'
import {
  QueryClient,
  QueryClientProvider,
  notifyManager,
  defaultScheduler,
} from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { skillEvaluationsApi } from '@/lib/api/skill-evaluations'
import type { SkillEvaluationRun, SkillEvaluationTrial } from '@/lib/types/skill-evaluation'
import { useSkillEvaluationRuns, useSkillEvaluationTrials } from '../use-skill-evaluations'

vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'account' } }) }))
vi.mock('../use-organizations', () => ({
  useActiveOrganization: () => ({
    activeOrganization: { id: 'organization', tenant_id: 'tenant' },
  }),
}))

const start = '2026-12-26T03:20:10.000Z'
function run(status: SkillEvaluationRun['status']): SkillEvaluationRun {
  return {
    id: 'run',
    skill_id: 'skill',
    evaluation_set_id: 'set',
    kind: 'agent',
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

function observe(initial: SkillEvaluationRun['status']) {
  vi.useFakeTimers({ now: new Date(start) })
  notifyManager.setScheduler(queueMicrotask)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children)
  let state = initial
  const initialRun = run(state)
  vi.spyOn(skillEvaluationsApi, 'listRuns').mockImplementation(async () => [run(state)])
  const finalReads: string[] = []
  vi.spyOn(skillEvaluationsApi, 'trials').mockImplementation(async () => {
    const id = state + '-' + new Date().toISOString()
    if (state === 'completed') finalReads.push(id)
    return [row(id)]
  })
  const live = renderHook(
    () => {
      const history = useSkillEvaluationRuns('skill', 'set', 'agent')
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
