import { act, fireEvent } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { skillEvaluationKeys } from '@/lib/hooks/use-skill-evaluations'
import { server } from '../../../../tests/setup'
import { screen, waitFor, within } from '../../../../tests/test-utils'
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

const button = (name: string) => screen.getByRole('button', { name })
const draft = () => screen.getByRole('textbox', { name: intake.name })
const first = { ...evaluationSet, evals: [evaluationSet.evals[0]] }
const other = { ...first, id: 'other', name: '다른 평가' }
const inspection = '*/api/skills/skill/inspection'
const runProposal = agentRun({
  kind: 'answer',
  summary: { status: 'proposal' },
  case_results: [{ input: 'check sample', expected_skill: 'sales' }],
})

describe('evaluation tab draft ownership', () => {
  beforeEach(prepare)

  it('retains edits as the list replaces cards, retries only the failed read and saves to the new URL and version', async () => {
    let sets = [first, other]
    let unavailable = false
    const sent = Promise.withResolvers<void>()
    const release = Promise.withResolvers<void>()
    let second: unknown
    server.use(
      http.get(base, () => (unavailable ? fail(503) : HttpResponse.json(sets))),
      http.put(base + '/set', async () => {
        sent.resolve()
        await release.promise
        sets = [{ ...first, id: 'successor' }, other]
        unavailable = true
        return HttpResponse.json(sets[0], { status: 201 })
      }),
      http.put(base + '/successor', async ({ request }) => {
        second = { body: await request.json(), version: request.headers.get('if-match') }
        sets = [{ ...first, name: 'pending edits', id: 'final' }, other]
        return HttpResponse.json(sets[0], { status: 201 })
      }),
    )
    const { user } = openTab()
    const card = await screen.findByTestId('evaluation-set-set')
    await user.click(within(card).getByRole('button', { name: intake.edit }))
    expect(button(intake.add)).toBeDisabled()
    expect(
      within(screen.getByTestId('evaluation-set-other')).getByRole('button', { name: intake.edit }),
    ).toBeDisabled()
    expect(draft()).toHaveFocus()
    await user.click(button(intake.save))
    await sent.promise
    fireEvent.change(draft(), { target: { value: 'pending edits' } })
    await act(async () => release.resolve())
    await screen.findByText(intake.caseEditor.savedRefreshFailed)
    expect(draft()).toHaveValue('pending edits')
    expect(button(intake.save)).toBeDisabled()
    unavailable = false
    await user.click(button(intake.caseEditor.retry))
    await screen.findByTestId('evaluation-set-successor')
    expect(draft()).toHaveValue('pending edits')
    expect(screen.queryByTestId('evaluation-set-set')).not.toBeInTheDocument()
    expect(second).toBeUndefined()
    await user.click(button(intake.save))
    await screen.findByTestId('evaluation-set-final')
    expect(second).toEqual({
      version: '"successor"',
      body: { name: 'pending edits', evals: first.evals },
    })
    await waitFor(() => expect(screen.queryByText(intake.caseEditor.draft)).not.toBeInTheDocument())
  })

  it.each(['access', 'organization', 'tenant', 'list'] as const)(
    'erases an open draft and ignores a delayed save after %s changes',
    async (action) => {
      const sent = Promise.withResolvers<AbortSignal>()
      const release = Promise.withResolvers<Response>()
      server.use(
        http.get(base, () => HttpResponse.json([first])),
        http.put(base + '/set', ({ request }) => {
          sent.resolve(request.signal)
          return release.promise
        }),
      )
      const view = openTab()
      await view.user.click(await screen.findByRole('button', { name: intake.edit }))
      fireEvent.change(draft(), { target: { value: 'private draft' } })
      await view.user.click(button(intake.save))
      const signal = await sent.promise
      if (action === 'tenant')
        act(() => {
          view.switchTenant()
        })
      if (action === 'organization')
        act(() => {
          view.switchOrganization()
        })
      if (action === 'access') view.change(false)
      if (action === 'list') {
        server.use(http.get(base, () => fail(403)))
        await act(async () => {
          await view.client.invalidateQueries({ queryKey: skillEvaluationKeys.lists('skill') })
        })
      }
      await waitFor(() => expect(signal.aborted).toBe(true))
      await act(async () =>
        release.resolve(HttpResponse.json({ ...first, id: 'delayed', name: 'late change' })),
      )
      expect(screen.queryByDisplayValue('private draft')).not.toBeInTheDocument()
      expect(screen.queryByText('late change')).not.toBeInTheDocument()
      expect(screen.queryByText(intake.caseEditor.draft)).not.toBeInTheDocument()
    },
  )

  it.each(['keyword', 'run'] as const)(
    'retains a %s proposal on a temporary source failure and ignores unrelated history denial',
    async (kind) => {
      let down = false
      const keyword = kind === 'keyword'
      server.use(
        http.get(base, () =>
          HttpResponse.json([{ ...first, latest_run: keyword ? null : runProposal }, other]),
        ),
        http.get(inspection, () =>
          keyword && down
            ? fail(503)
            : HttpResponse.json({
                hold_state: 'active',
                keyword_preview: keyword
                  ? [{ input: 'keyword sample', expected_skill: 'sales', selected: true }]
                  : [],
              }),
        ),
        http.get(runs, () =>
          !keyword && down ? fail(503) : HttpResponse.json(keyword ? [] : [runProposal]),
        ),
        http.get(base + '/other/runs', () => fail(403)),
      )
      const { client, user } = openTab()
      if (keyword) await user.click(await screen.findByText(/무료 키워드 예비 평가/))
      await user.click(await screen.findByRole('button', { name: intake.reviewProposal }))
      fireEvent.change(draft(), { target: { value: 'keep draft' } })
      down = true
      await act(async () => {
        await client.invalidateQueries({
          predicate: (q) =>
            keyword ? q.queryKey.includes('installed') : q.queryKey.includes('runs'),
        })
      })
      await screen.findByText(messages.agent.proposalFailed)
      expect(draft()).toHaveValue('keep draft')
      down = false
      await user.click(button(messages.agent.reload))
      await waitFor(() =>
        expect(screen.queryByText(messages.agent.proposalFailed)).not.toBeInTheDocument(),
      )
      await user.click(within(screen.getByTestId('evaluation-set-other')).getByText(other.name))
      await screen.findByText(messages.agent.accessLost)
      expect(draft()).toHaveValue('keep draft')
    },
  )

  it.each([401, 403, 404])(
    'closes only the affected run proposal on %i and requires an explicit new review',
    async (status) => {
      let denied = false
      server.use(
        http.get(base, () => HttpResponse.json([{ ...first, latest_run: runProposal }, other])),
        http.get(runs, () => (denied ? fail(status) : HttpResponse.json([runProposal]))),
      )
      const { client, user } = openTab()
      await user.click(await screen.findByRole('button', { name: intake.reviewProposal }))
      fireEvent.change(draft(), { target: { value: 'discard this' } })
      await user.click(within(screen.getByTestId('evaluation-set-other')).getByText(other.name))
      await screen.findByText(messages.noRunHistory)
      denied = true
      await act(async () => {
        await client.invalidateQueries({
          queryKey: skillEvaluationKeys.runs(scope, 'skill', 'set', 'answer'),
          exact: true,
        })
      })
      await waitFor(() =>
        expect(screen.queryByText(intake.caseEditor.draft)).not.toBeInTheDocument(),
      )
      denied = false
      await user.click(within(screen.getByTestId('evaluation-set-set')).getByText(first.name))
      const review = await screen.findByRole('button', { name: intake.reviewProposal })
      expect(screen.queryByDisplayValue('discard this')).not.toBeInTheDocument()
      expect(screen.queryByText(intake.caseEditor.draft)).not.toBeInTheDocument()
      await user.click(review)
      expect(draft()).toHaveValue('')
    },
  )

  it.each([401, 403, 404])(
    'closes a keyword proposal on %i without reopening it when access returns',
    async (status) => {
      let denied = false
      server.use(
        http.get(inspection, () =>
          denied
            ? fail(status)
            : HttpResponse.json({
                hold_state: 'active',
                keyword_preview: [
                  { input: 'keyword sample', expected_skill: 'sales', selected: true },
                ],
              }),
        ),
      )
      const { client, user } = openTab()
      const refresh = () =>
        act(async () => {
          await client.invalidateQueries({ predicate: (q) => q.queryKey.includes('installed') })
        })
      await user.click(await screen.findByText(/무료 키워드 예비 평가/))
      await user.click(button(intake.reviewProposal))
      fireEvent.change(draft(), { target: { value: 'discard keyword draft' } })
      denied = true
      await refresh()
      await waitFor(() =>
        expect(screen.queryByText(intake.caseEditor.draft)).not.toBeInTheDocument(),
      )
      denied = false
      await refresh()
      await screen.findByText(/무료 키워드 예비 평가/)
      expect(screen.queryByText(intake.caseEditor.draft)).not.toBeInTheDocument()
      expect(screen.queryByDisplayValue('discard keyword draft')).not.toBeInTheDocument()
    },
  )
})
