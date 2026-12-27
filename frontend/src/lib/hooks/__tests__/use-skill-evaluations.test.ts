import { renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

import {
  skillEvaluationKeys,
  skillEvaluationRunsRefetchInterval,
  useInvalidateSkillMetricsOnRunCompletion,
} from '../use-skill-evaluations'
import { skillQueryKeys } from '@/lib/query-keys/skills'
import type { SkillEvaluationRun } from '@/lib/types/skill-evaluation'

function run(status: SkillEvaluationRun['status']): SkillEvaluationRun {
  return {
    id: `run-${status}`,
    skill_id: 'skill-1',
    evaluation_set_id: 'set-1',
    status,
    skill_version: null,
    skill_content_hash: 'hash-1',
    runner_model: null,
    summary: null,
    benchmark: null,
    case_results: null,
    error_message: null,
    cancellation_requested_at: null,
    cancellation_reason: null,
    started_at: null,
    completed_at: null,
    created_at: '2026-06-15T00:00:00.000Z',
    updated_at: '2026-06-15T00:00:00.000Z',
  }
}

function createWrapper(queryClient: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return createElement(QueryClientProvider, { client: queryClient }, children)
  }
}

describe('skill evaluation hooks', () => {
  it('polls active answer and agent histories every two seconds', () => {
    expect(skillEvaluationRunsRefetchInterval([run('queued')])).toBe(2000)
    expect(skillEvaluationRunsRefetchInterval([run('running')])).toBe(2000)
    expect(skillEvaluationRunsRefetchInterval([run('grading')])).toBe(2000)
    expect(skillEvaluationRunsRefetchInterval([{ ...run('running'), kind: 'agent' }])).toBe(2000)
  })

  it('stops polling when all evaluation runs are terminal', () => {
    expect(skillEvaluationRunsRefetchInterval([run('completed'), run('failed')])).toBe(false)
    expect(skillEvaluationRunsRefetchInterval([])).toBe(false)
    expect(skillEvaluationRunsRefetchInterval(undefined)).toBe(false)
  })

  it('invalidates skill usage, version stats, and feedback when an active run completes', () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    })
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries')
    const { rerender } = renderHook(
      ({ runs }) => useInvalidateSkillMetricsOnRunCompletion('skill-1', runs),
      {
        initialProps: { runs: [run('running')] },
        wrapper: createWrapper(queryClient),
      },
    )

    invalidateSpy.mockClear()
    rerender({ runs: [{ ...run('completed'), id: 'run-running' }] })

    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: skillEvaluationKeys.versionStats('skill-1'),
    })
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: skillEvaluationKeys.lists('skill-1'),
    })
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: skillQueryKeys.detail('skill-1'),
      exact: true,
    })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: skillQueryKeys.feedback('skill-1') })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: skillQueryKeys.usageRoot('skill-1') })
  })

  it.each([
    ['another set', [{ ...run('completed'), evaluation_set_id: 'set-2' }]],
    ['an agent', [{ ...run('running'), kind: 'agent' }]],
    ['a loading history', undefined],
  ] as const)('updates metrics when the original answer ends while viewing %s', (_, next) => {
    const client = new QueryClient()
    const usage = skillQueryKeys.usage('skill-1', 30)
    const stats = skillEvaluationKeys.versionStats('skill-1')
    client.setQueryData(usage, { ready: true })
    client.setQueryData(stats, { ready: true })
    const initialProps: {
      runs: readonly SkillEvaluationRun[] | undefined
      listed: SkillEvaluationRun
    } = {
      runs: [run('running')],
      listed: run('running'),
    }
    const view = renderHook(
      ({ runs, listed }) =>
        useInvalidateSkillMetricsOnRunCompletion('skill-1', runs, [
          { id: 'set-1', skill_id: 'skill-1', latest_run: listed },
        ]),
      { initialProps, wrapper: createWrapper(client) },
    )
    view.rerender({ runs: next, listed: run('running') })
    expect(client.getQueryState(usage)?.isInvalidated).toBe(false)
    expect(client.getQueryState(stats)?.isInvalidated).toBe(false)
    view.rerender({ runs: next, listed: { ...run('completed'), id: 'run-running' } })
    expect(client.getQueryState(usage)?.isInvalidated).toBe(true)
    expect(client.getQueryState(stats)?.isInvalidated).toBe(true)
    view.unmount()
  })

  it.each([
    ['loading a different set', undefined],
    ['opening a different answer', [run('completed')]],
    ['switching to an agent', [{ ...run('completed'), kind: 'agent', id: 'run-running' }]],
    [
      'opening a different set',
      [{ ...run('completed'), id: 'run-running', evaluation_set_id: 'other' }],
    ],
  ] as const)('does not treat %s as an answer completing', (_, next) => {
    const client = new QueryClient()
    const usage = skillQueryKeys.usageRoot('skill-1')
    client.setQueryData(usage, { fresh: true })
    const initialProps: { runs: readonly SkillEvaluationRun[] | undefined } = {
      runs: [run('running')],
    }
    const view = renderHook(
      ({ runs }) => useInvalidateSkillMetricsOnRunCompletion('skill-1', runs),
      { initialProps, wrapper: createWrapper(client) },
    )
    view.rerender({ runs: next })
    expect(client.getQueryState(usage)?.isInvalidated).toBe(false)
    view.unmount()
  })
})
