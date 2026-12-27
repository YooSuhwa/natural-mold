import { QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { skillEvaluationKeys } from '@/lib/hooks/use-skill-evaluations'
import { useSkill } from '@/lib/hooks/use-skills'
import { skillQueryKeys } from '@/lib/query-keys/skills'
import { server } from '../../../../tests/setup'
import { screen, waitFor } from '../../../../tests/test-utils'
import {
  agentRun,
  base,
  evaluationSet,
  fail,
  intake,
  messages,
  openTab,
  prepare,
  runs,
  scope,
} from './agent-evaluation-fixtures'

vi.mock('../skill-feedback-card', () => ({ SkillFeedbackCard: () => null }))
vi.mock('../skill-usage-summary-card', () => ({ SkillUsageSummaryCard: () => null }))

const current = skillEvaluationKeys.list(scope, 'skill', false)
const archived = skillEvaluationKeys.list(scope, 'skill', true)
const oldSet = { ...evaluationSet, id: 'previous', name: '보관한 세트' }
const isArchive = (request: Request) => new URL(request.url).searchParams.get('archived') === 'true'
const grading = agentRun({
  id: 'reply',
  kind: 'answer',
  status: 'grading',
  completed_at: null,
  case_results: null,
  summary: null,
})

describe('evaluation archive', () => {
  beforeEach(prepare)

  it.each([true, false])(
    'refreshes the answer header and metrics while viewing archived sets (empty archive %s)',
    async (empty) => {
      let answer = grading
      server.use(
        http.get('*/api/skills/skill', () =>
          HttpResponse.json({
            id: 'skill',
            latest_evaluation_summary: {
              status: answer.status === 'completed' ? 'passed' : answer.status,
              latest_run_id: answer.id,
              evaluation_set_id: answer.evaluation_set_id,
            },
          }),
        ),
        http.get(base, ({ request }) => {
          if (isArchive(request)) return HttpResponse.json(empty ? [] : [oldSet])
          return HttpResponse.json([{ ...evaluationSet, latest_run: answer }])
        }),
        http.get(runs, () => HttpResponse.json([answer])),
        http.get(base + '/version-stats', () =>
          HttpResponse.json([
            {
              skill_version: '1.0',
              run_count: 1,
              latest_pass_rate: answer.status === 'completed' ? 1 : 0.5,
            },
          ]),
        ),
      )
      const { client, user } = openTab()
      const header = renderHook(() => useSkill('skill').data?.latest_evaluation_summary?.status, {
        wrapper: ({ children }) => (
          <QueryClientProvider client={client}>{children}</QueryClientProvider>
        ),
      })
      expect(await screen.findByTestId('evaluation-history-reply')).toHaveTextContent(
        messages.status.grading,
      )
      await waitFor(() => expect(header.result.current).toBe('grading'))
      expect(client.getQueryData(archived)).toBeUndefined()
      await user.click(screen.getByRole('button', { name: intake.archivedSets }))
      await screen.findByText(empty ? intake.emptyArchive : /보관한 세트/)
      expect(screen.queryByTestId('evaluation-history-reply')).not.toBeInTheDocument()
      const usage = skillQueryKeys.usage('skill', 30)
      const feedback = skillQueryKeys.feedback('skill')
      client.setQueryData(usage, { fresh: true })
      client.setQueryData(feedback, { fresh: true })
      answer = { ...grading, status: 'completed', summary: { pass_rate: 1 } }
      await act(async () => {
        await client.refetchQueries({ queryKey: current, type: 'active' })
      })
      await waitFor(() => expect(header.result.current).toBe('passed'))
      expect(client.getQueryState(usage)?.isInvalidated).toBe(true)
      expect(client.getQueryState(feedback)?.isInvalidated).toBe(true)
      if (!empty) {
        await waitFor(() =>
          expect(screen.getByTestId('skill-version-pass-rate-panel')).toHaveTextContent('100%'),
        )
      }
      await user.click(screen.getByRole('button', { name: intake.activeSets }))
      expect(await screen.findByTestId('evaluation-history-reply')).toHaveTextContent(
        messages.status.completed,
      )
      await waitFor(() => expect(client.getQueryData(archived)).toBeUndefined())
    },
  )

  it('discards a delayed answer poll and the archive selection when the organization changes', async () => {
    let pending: AbortSignal | undefined
    const release = Promise.withResolvers<Response>()
    server.use(
      http.get(base, ({ request }) =>
        HttpResponse.json(
          isArchive(request) ? [oldSet] : [{ ...evaluationSet, latest_run: grading }],
        ),
      ),
      http.get(runs, () => HttpResponse.json([grading])),
    )
    const { client, user, switchOrganization } = openTab()
    await user.click(await screen.findByRole('button', { name: intake.archivedSets }))
    await screen.findByText(/보관한 세트/)
    server.use(
      http.get(base, ({ request }) => {
        pending = request.signal
        return release.promise
      }),
    )
    const refresh = client.refetchQueries({ queryKey: current, type: 'active' })
    await waitFor(() => expect(pending).toBeDefined())
    const usage = skillQueryKeys.usage('skill', 30)
    client.setQueryData(usage, { fresh: true })
    server.use(
      http.get(base, () =>
        HttpResponse.json([{ ...evaluationSet, id: 'next', name: '새 조직 세트' }]),
      ),
    )
    act(() => {
      switchOrganization()
    })
    await screen.findByTestId('evaluation-set-next')
    expect(pending?.aborted).toBe(true)
    await act(async () => {
      release.resolve(
        HttpResponse.json([{ ...evaluationSet, latest_run: { ...grading, status: 'failed' } }]),
      )
      await refresh
    })
    expect(screen.queryByText(/보관한 세트/)).not.toBeInTheDocument()
    expect(screen.queryByTestId('evaluation-history-reply')).not.toBeInTheDocument()
    expect(client.getQueryState(usage)?.isInvalidated).toBe(false)
    await waitFor(() => expect(client.getQueryData(current)).toBeUndefined())
    expect(client.getQueryData(archived)).toBeUndefined()
  })

  it('preserves the archive while checking access but forgets it on a confirmed downgrade', async () => {
    window.history.replaceState({ route: 'unchanged' }, '')
    server.use(
      http.get(base, ({ request }) =>
        HttpResponse.json(isArchive(request) ? [oldSet] : [evaluationSet]),
      ),
    )
    const { user, checkingAccess, change } = openTab()
    await user.click(await screen.findByRole('button', { name: intake.archivedSets }))
    await screen.findByText(/보관한 세트/)
    checkingAccess()
    await screen.findByTestId('evaluation-set-set')
    change(true)
    await screen.findByText(/보관한 세트/)
    change(false)
    await screen.findByTestId('evaluation-set-set')
    change(true)
    await screen.findByRole('button', { name: intake.archivedSets })
    expect(screen.queryByText(/보관한 세트/)).not.toBeInTheDocument()
    expect(window.history.state.route).toBe('unchanged')
  })

  it('forgets the archived view after access is revoked and later restored', async () => {
    window.history.replaceState({ route: 'unchanged' }, '')
    let denied = false
    server.use(
      http.get(base, ({ request }) => {
        if (denied) return fail(403)
        return HttpResponse.json(isArchive(request) ? [oldSet] : [evaluationSet])
      }),
    )
    const { client, user } = openTab()
    await user.click(await screen.findByRole('button', { name: intake.archivedSets }))
    await screen.findByText(/보관한 세트/)
    denied = true
    await act(async () => {
      await client.refetchQueries({ queryKey: archived, type: 'active' })
    })
    await screen.findByText(messages.agent.accessLost)
    denied = false
    await user.click(screen.getByRole('button', { name: messages.agent.reload }))
    await screen.findByTestId('evaluation-set-set')
    expect(screen.queryByText(/보관한 세트/)).not.toBeInTheDocument()
    expect(window.history.state.route).toBe('unchanged')
  })

  it('hides cached archived sets after the active list loses access and restores only an allowed selection', async () => {
    let denied = false
    server.use(
      http.get(base, ({ request }) => {
        if (isArchive(request)) return HttpResponse.json([oldSet])
        if (denied) return fail(403)
        return HttpResponse.json([{ ...evaluationSet, latest_run: grading }])
      }),
      http.get(runs, () => HttpResponse.json([grading])),
    )
    const { client, user, change } = openTab()
    await user.click(await screen.findByRole('button', { name: intake.archivedSets }))
    await screen.findByText(/보관한 세트/)
    denied = true
    await act(async () => {
      await client.refetchQueries({ queryKey: current, type: 'active' })
    })
    await screen.findByText(messages.agent.accessLost)
    expect(screen.queryByText(/보관한 세트/)).not.toBeInTheDocument()
    await waitFor(() => expect(client.getQueryData(archived)).toBeUndefined())
    denied = false
    change(false)
    await screen.findByTestId('evaluation-set-set')
    expect(screen.queryByRole('button', { name: intake.archivedSets })).not.toBeInTheDocument()
    expect(screen.queryByText(/보관한 세트/)).not.toBeInTheDocument()
  })
})
