import { act, fireEvent } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { skillEvaluationKeys } from '@/lib/hooks/use-skill-evaluations'
import { server } from '../../../../tests/setup'
import { render, screen, waitFor, within } from '../../../../tests/test-utils'
import { SkillEvaluationEstimateDialog } from '../skill-evaluation-estimate-dialog'
import {
  agentRun,
  base,
  evaluationSet,
  fail,
  messages,
  intake,
  openTab,
  prepare,
  quote,
  runs,
} from './agent-evaluation-fixtures'

vi.mock('../skill-feedback-card', () => ({ SkillFeedbackCard: () => null }))
vi.mock('../skill-usage-summary-card', () => ({ SkillUsageSummaryCard: () => null }))

const role = (name: string) => screen.getByRole('button', { name })
const consent = (kind: string) => screen.getByTestId('consent-' + kind)
const estimate = () => screen.getByTestId('agent-estimate')
const confirm = () => role(messages.estimateConfirm)
const endpoint = base + '/set/estimate'

describe('evaluation set selection and consent lifetime', () => {
  beforeEach(prepare)

  it('starts a scriptless translation set in answer mode and explains the unavailable agent option', async () => {
    server.use(
      http.get(base, () =>
        HttpResponse.json([
          {
            ...evaluationSet,
            name: '번역 품질',
            evals: [{ input: 'Translate hello into Korean.', expected: '안녕하세요' }],
          },
        ]),
      ),
      http.get(base + '/agent-availability', () =>
        HttpResponse.json({
          available: false,
          reason_code: 'no_script',
          grader_model_id: 'text_primary',
        }),
      ),
    )
    openTab()
    const agent = await screen.findByRole('radio', { name: messages.agent.run })
    await waitFor(() =>
      expect(agent).toHaveAccessibleDescription(
        expect.stringContaining(messages.agent.failures.no_script),
      ),
    )
    expect(agent).not.toBeChecked()
    expect(screen.getByRole('radio', { name: messages.agent.answer })).toBeChecked()
    expect(screen.getByTestId('answer-estimate')).toBeEnabled()
    expect(screen.queryByTestId('agent-estimate')).not.toBeInTheDocument()
  })

  it.each(['consent', 'confirm', 'comparison', 'cancel'] as const)(
    'expires a quote while the consent dialog is open and recovers focus from %s only when necessary',
    async (target) => {
      vi.useFakeTimers({ now: new Date('2026-12-26T03:20:10.000Z') })
      const onConfirm = vi.fn()
      try {
        const view = render(
          <SkillEvaluationEstimateDialog
            open
            quoted
            hasPositive
            setName={evaluationSet.name}
            estimate={quote({ expires_at: '2026-12-26T03:21:10.000Z' })}
            agentOptions={{
              version: 2,
              kind: 'agent',
              repeats: 1,
              case_indexes: [0, 1, 2],
              baseline_comparison: true,
              grader_model_id: 'text_primary',
            }}
            isPending={false}
            isEstimating={false}
            baselineComparison
            onBaselineComparisonChange={vi.fn()}
            onOpenChange={vi.fn()}
            onConfirm={onConfirm}
          />,
        )
        for (const key of ['paid', 'external', 'command']) fireEvent.click(consent(key))
        expect(confirm()).toBeEnabled()
        await act(async () => {
          await vi.advanceTimersByTimeAsync(59_999)
        })
        expect(confirm()).toBeEnabled()
        const previous = {
          consent: consent('command'),
          confirm: confirm(),
          comparison: screen.getByTestId('estimate-baseline-toggle'),
          cancel: role(messages.estimateCancel),
        }[target]
        previous.focus()
        expect(previous).toHaveFocus()
        await act(async () => {
          await vi.advanceTimersByTimeAsync(1)
        })
        const alert = screen.getByRole('alert')
        expect(alert).toHaveTextContent(messages.agent.failures.quote_expired)
        expect(target === 'cancel' ? previous : alert).toHaveFocus()
        expect(confirm()).toBeDisabled()
        expect(confirm()).toHaveAccessibleDescription(messages.agent.failures.quote_expired)
        for (const key of ['paid', 'external', 'command']) {
          expect(screen.queryByTestId('consent-' + key)).not.toBeInTheDocument()
        }
        fireEvent.click(confirm())
        expect(onConfirm).not.toHaveBeenCalled()
        view.unmount()
      } finally {
        vi.useRealTimers()
      }
    },
  )

  it('selects the requested set when starting an estimate directly on a different card', async () => {
    const other = { ...evaluationSet, id: 'other', name: '비교 세트' }
    server.use(
      http.get(base, () =>
        HttpResponse.json([other, { ...evaluationSet, latest_agent_run: agentRun() }]),
      ),
    )
    const { user } = openTab()
    const card = within(await screen.findByTestId('evaluation-set-set'))
    const selection = card.getByRole('button', { pressed: false })
    const button = card.getByTestId('agent-estimate')
    await waitFor(() => expect(button).toBeEnabled())
    await user.click(button)
    const dialog = await screen.findByRole('alertdialog')
    expect(selection).toHaveAttribute('aria-pressed', 'true')
    expect(dialog).toHaveTextContent(evaluationSet.name)
    expect(confirm()).toBeDisabled()
  })

  it.each(['replaced', 'deselected'] as const)(
    'discards a late quote when the original set is %s and requires fresh consent on its successor',
    async (change) => {
      const original = { ...evaluationSet, latest_agent_run: agentRun() }
      const successor = { ...evaluationSet, id: 'successor', name: '새 기준' }
      let active = change === 'replaced' ? [original] : [original, successor]
      const ready = Promise.withResolvers<AbortSignal>()
      const pending = Promise.withResolvers<Response>()
      server.use(
        http.get(base, () => HttpResponse.json(active)),
        http.post(endpoint, ({ request }) => {
          ready.resolve(request.signal)
          return pending.promise
        }),
        http.post(base + '/successor/estimate', () =>
          HttpResponse.json(quote({ quote_id: 'new', maximum_usd: '9.00000000' })),
        ),
      )
      const { user, client } = openTab()
      const first = await screen.findByTestId('evaluation-set-set')
      const firstEstimate = within(first).getByTestId('agent-estimate')
      await waitFor(() => expect(firstEstimate).toBeEnabled())
      await user.click(firstEstimate)
      const signal = await ready.promise
      if (change === 'replaced') {
        active = [successor]
        await act(async () => {
          await client.invalidateQueries({ queryKey: skillEvaluationKeys.lists('skill') })
        })
        await waitFor(() => expect(first).not.toBeInTheDocument())
      } else {
        const next = within(screen.getByTestId('evaluation-set-successor'))
        await user.click(next.getByRole('button', { pressed: false }))
      }
      const next = within(await screen.findByTestId('evaluation-set-successor'))
      expect(next.getByRole('button', { pressed: true })).toHaveTextContent('새 기준')
      await act(async () => pending.resolve(HttpResponse.json(quote())))
      if (change === 'deselected') await waitFor(() => expect(firstEstimate).toBeEnabled())
      expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
      expect(signal.aborted).toBe(true)
      await user.click(next.getByRole('radio', { name: messages.agent.run }))
      const newEstimate = next.getByTestId('agent-estimate')
      await waitFor(() => expect(newEstimate).toBeEnabled())
      await user.click(newEstimate)
      const dialog = await screen.findByRole('alertdialog')
      expect(dialog).toHaveTextContent('$9.00000000')
      expect(dialog).not.toHaveTextContent('$11.46470400')
      for (const key of ['paid', 'external', 'command']) expect(consent(key)).not.toBeChecked()
      expect(confirm()).toBeDisabled()
    },
  )

  it.each(['answer', 'generate'] as const)(
    'returns to the correct %s button if the estimate is cancelled',
    async (action) => {
      const pending = Promise.withResolvers<Response>()
      server.use(http.post(endpoint, () => pending.promise))
      const { user } = openTab()
      const opener =
        action === 'generate'
          ? await screen.findByRole('button', { name: intake.generate })
          : await screen.findByTestId('answer-estimate')
      await user.click(opener)
      await waitFor(() => expect(opener).toBeDisabled())
      opener.blur()
      await act(async () =>
        pending.resolve(
          HttpResponse.json(
            quote({ kind: 'answer', requires_command_consent: false, slot_models: null }),
          ),
        ),
      )
      const dialog = await screen.findByRole('alertdialog')
      await user.click(role(messages.estimateCancel))
      await waitFor(() => expect(dialog).not.toBeInTheDocument())
      await waitFor(() => expect(opener).toHaveFocus())
    },
  )

  it.each(['escape', 'cancel', 'expired'] as const)(
    'returns keyboard focus to the estimate button after closing with %s',
    async (reason) => {
      const pending = Promise.withResolvers<Response>()
      const failure = Promise.withResolvers<Response>()
      server.use(
        http.post(endpoint, () => pending.promise),
        http.post(runs, () => failure.promise),
      )
      const { user, chooseAgent } = openTab()
      await chooseAgent()
      const opener = estimate()
      await waitFor(() => expect(opener).toBeEnabled())
      opener.focus()
      await user.keyboard('{Enter}')
      await waitFor(() => expect(opener).toBeDisabled())
      opener.blur()
      await act(async () => pending.resolve(HttpResponse.json(quote())))
      const dialog = await screen.findByRole('alertdialog')
      await waitFor(() => expect(within(dialog).getByRole('heading')).toHaveFocus())
      if (reason === 'expired') {
        for (const key of ['paid', 'external', 'command']) await user.click(consent(key))
        const submit = confirm()
        submit.focus()
        await user.keyboard('{Enter}')
        await waitFor(() => expect(submit).toBeDisabled())
        submit.blur()
        expect(document.body).toHaveFocus()
        await act(async () => failure.resolve(fail(409, 'quote_expired')))
        const alert = await within(dialog).findByRole('alert')
        expect(alert).toHaveTextContent(messages.agent.failures.quote_expired)
        await waitFor(() => expect(alert).toHaveFocus())
        expect(submit).toHaveAccessibleDescription(messages.agent.failures.quote_expired)
        await user.tab()
        expect(role(messages.estimateCancel)).toHaveFocus()
      }
      if (reason === 'cancel') await user.click(role(messages.estimateCancel))
      else await user.keyboard('{Escape}')
      await waitFor(() => expect(dialog).not.toBeInTheDocument())
      await waitFor(() => expect(opener).toHaveFocus())
    },
  )
})
