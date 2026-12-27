import { act } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { skillEvaluationKeys } from '@/lib/hooks/use-skill-evaluations'
import { server } from '../../../../tests/setup'
import { screen, waitFor, within } from '../../../../tests/test-utils'
import {
  agentRun,
  base,
  scope,
  evaluationSet,
  english,
  fail,
  intake,
  messages,
  openTab,
  prepare,
  quote,
  runs,
  withRuns,
} from './agent-evaluation-fixtures'

vi.mock('../skill-feedback-card', () => ({ SkillFeedbackCard: () => null }))
vi.mock('../skill-usage-summary-card', () => ({ SkillUsageSummaryCard: () => null }))

const role = (name: string) => screen.getByRole('button', { name })
const consent = (kind: string) => screen.getByTestId('consent-' + kind)
const item = (index: number) => screen.getByTestId('agent-case-' + index)
const estimate = () => screen.getByTestId('agent-estimate')
const confirm = () => role(messages.estimateConfirm)
const endpoint = base + '/set/estimate'
const answer = { kind: 'answer', requires_command_consent: false, slot_models: null } as const

describe('evaluation setup and consent', () => {
  beforeEach(prepare)

  it.each(['ko', 'en'] as const)(
    'labels the next settings independently of the reopened %s run',
    async (locale) => {
      const t = locale === 'ko' ? messages : english
      const previous = agentRun({ id: 'chosen', created_at: '2026-01-01T00:00:00Z' })
      withRuns([agentRun({ id: 'recent' }), previous])
      const first = openTab({ locale })
      await first.user.click(await screen.findByTestId('evaluation-history-chosen'))
      await first.user.click(item(0))
      await first.user.selectOptions(screen.getByTestId('agent-grader-model'), 'text_fallback')
      await first.user.selectOptions(screen.getByTestId('agent-repeats'), '3')
      expect(item(0)).not.toBeChecked()
      first.unmount()

      const { user } = openTab({ locale })
      const selected = await screen.findByTestId('evaluation-history-chosen')
      expect(selected).toHaveAttribute('aria-pressed', 'true')
      const settings = await screen.findByRole('group', { name: t.agent.nextSettings })
      expect(settings).toHaveTextContent(t.agent.nextSettings)
      for (const index of [0, 1, 2])
        expect(within(settings).getByTestId('agent-case-' + index)).toBeChecked()
      expect(within(settings).getByTestId('agent-case-7')).not.toBeChecked()
      expect(within(settings).getByTestId('agent-repeats')).toHaveValue('1')
      expect(within(settings).getByTestId('agent-grader-model')).toHaveValue('text_primary')
      expect(screen.getByTestId('agent-run-detail')).toHaveAttribute('data-run-id', 'chosen')
      expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()

      await waitFor(() => expect(estimate()).toBeEnabled())
      await user.click(estimate())
      const dialog = within(await screen.findByRole('alertdialog'))
      const definition = (label: string) => {
        const term = dialog.getByText(label, { selector: 'dt' })
        expect(dialog.getAllByRole('term')).toContain(term)
        expect(term.nextElementSibling).toHaveRole('definition')
        return term.nextElementSibling
      }
      expect(definition(t.agent.trialCount)).toHaveTextContent(
        locale === 'ko' ? '사례마다 1회 · 6회' : '1 per case · 6',
      )
      expect(definition(locale === 'ko' ? '시행별 제한' : 'Limits per trial')).toHaveTextContent(
        locale === 'ko'
          ? '시행마다 최대 10단계 · 600초'
          : 'Up to 10 steps and 600 seconds per trial',
      )
    },
  )

  it('defaults to three cases and one repeat, keeps original indexes and gates all three consents', async () => {
    const first = quote({
      quote_id: 'separate',
      case_count: 2,
      case_indexes: [2, 7],
      max_trials: 4,
      max_model_calls: 48,
      maximum_usd: '7.29907200',
      slot_models: {
        agent: { provider: 'anthropic', model_name: 'example-runner' },
        grade: { provider: 'openai', model_name: 'example-grader' },
      },
    })
    const request = {
      version: 2,
      kind: 'agent',
      case_indexes: [2, 7],
      repeats: 1,
      baseline_comparison: true,
      runner_model_id: 'text_primary',
      grader_model_id: 'text_fallback',
    }
    let estimated: unknown
    let submitted: unknown
    const created = agentRun({
      id: 'just-created',
      status: 'queued',
      completed_trials: 0,
      started_at: null,
      completed_at: null,
    })
    server.use(
      http.post(endpoint, async ({ request }) => {
        estimated = await request.json()
        return HttpResponse.json(first)
      }),
      http.post(runs, async ({ request }) => {
        submitted = await request.json()
        return HttpResponse.json(created, { status: 201 })
      }),
      http.get(runs, () => HttpResponse.json(submitted ? [created] : [])),
    )
    const { user, chooseAgent } = openTab()
    await chooseAgent()
    expect(screen.queryByText(messages.agent.nextSettings)).not.toBeInTheDocument()
    expect(item(0)).toBeChecked()
    expect(item(1)).toBeChecked()
    expect(item(2)).toBeChecked()
    expect(item(3)).not.toBeChecked()
    expect(screen.getByTestId('agent-repeats')).toHaveValue('1')
    expect(screen.getByRole('checkbox', { name: messages.agent.compare })).toBeChecked()
    await user.click(item(3))
    await user.click(item(4))
    expect(item(5)).toHaveAttribute('aria-disabled', 'true')
    for (const index of [0, 1, 3, 4, 7]) await user.click(item(index))
    await user.selectOptions(screen.getByTestId('agent-grader-model'), 'text_fallback')
    await waitFor(() => expect(estimate()).toBeEnabled())
    await user.click(estimate())
    const dialog = await screen.findByRole('alertdialog')
    expect(estimated).toEqual(request)
    expect(dialog).toHaveTextContent('사례 3, 사례 8')
    expect(dialog).toHaveTextContent('Anthropic · example-runner')
    expect(dialog).toHaveTextContent('OpenAI · example-grader')
    expect(dialog).toHaveTextContent('revision')
    expect(dialog).toHaveTextContent('$7.29907200')
    expect(within(dialog).queryByText(messages.estimateCost)).not.toBeInTheDocument()
    expect(within(dialog).getByTestId('estimate-cost')).toHaveTextContent('$7.29907200')
    expect(dialog).toHaveTextContent('동의 0/3')
    for (const type of ['paid', 'external', 'command']) {
      expect(consent(type)).not.toBeChecked()
      expect(confirm()).toBeDisabled()
      await user.click(consent(type))
    }
    expect(dialog).toHaveTextContent('동의 3/3')
    expect(confirm()).toBeEnabled()
    expect(submitted).toBeUndefined()
    await user.click(confirm())
    await waitFor(() =>
      expect(screen.getByTestId('agent-run-detail')).toHaveAttribute('data-run-id', 'just-created'),
    )
    expect(submitted).toEqual({
      ...request,
      paid_consent: true,
      external_consent: true,
      command_consent: true,
      quote_id: 'separate',
      expires_at: first.expires_at,
      budget_usd: first.maximum_usd,
    })
    expect(screen.getByTestId('cancel-run-just-created')).toBeInTheDocument()
  })

  it('removes the baseline and goal grading for cases that must avoid using the skill', async () => {
    let estimated: unknown
    server.use(
      http.get(base, () =>
        HttpResponse.json([{ ...evaluationSet, evals: [evaluationSet.evals[5]] }]),
      ),
      http.post(endpoint, async ({ request }) => {
        estimated = await request.json()
        return HttpResponse.json(
          quote({
            case_indexes: [0],
            case_count: 1,
            max_trials: 1,
            uses_baseline_comparison: false,
            slot_models: { agent: { provider: 'anthropic', model_name: 'example-runner' } },
          }),
        )
      }),
    )
    const { user, chooseAgent } = openTab()
    await chooseAgent()
    await waitFor(() => expect(estimate()).toBeEnabled())
    expect(screen.getByText(messages.agent.noPositive)).toBeInTheDocument()
    await user.click(estimate())
    const dialog = await screen.findByRole('alertdialog')
    expect(estimated).toEqual({
      version: 2,
      kind: 'agent',
      case_indexes: [0],
      repeats: 1,
      baseline_comparison: false,
      grader_model_id: 'text_primary',
    })
    expect(dialog).toHaveTextContent(messages.agent.noGrader)
    expect(dialog).toHaveTextContent(messages.agent.externalWithoutGrading)
    expect(within(dialog).queryByTestId('estimate-baseline-toggle')).not.toBeInTheDocument()
  })

  it('opens at the estimate heading before focusing controls further down the page', async () => {
    const { user, chooseAgent } = openTab()
    await chooseAgent()
    await waitFor(() => expect(estimate()).toBeEnabled())
    await user.click(estimate())
    const dialog = await screen.findByRole('alertdialog')
    const title = within(dialog).getByRole('heading', { name: messages.agent.reviewTitle })
    await waitFor(() => expect(title).toHaveFocus())
    await user.tab()
    expect(screen.getByTestId('estimate-baseline-toggle')).toHaveFocus()
    await user.tab()
    expect(consent('paid')).toHaveFocus()
  })

  it('requires renewed consent after a comparison or grader change and discards the dialog after a revision change', async () => {
    server.use(
      http.post(endpoint, async ({ request }) => {
        const data = await request.json()
        const same =
          typeof data === 'object' &&
          data &&
          'grader_model_id' in data &&
          data.grader_model_id === 'text_primary'
        const baseline = !!(
          typeof data === 'object' &&
          data &&
          'baseline_comparison' in data &&
          data.baseline_comparison
        )
        return HttpResponse.json(
          quote({
            quote_id: same ? (baseline ? 'one' : 'two') : 'third',
            uses_baseline_comparison: baseline,
            max_trials: baseline ? 6 : 3,
            maximum_usd: baseline ? '11.46470400' : '5.73235200',
            slot_models: {
              agent: { provider: 'anthropic', model_name: 'example-runner' },
              grade: { provider: 'openai', model_name: same ? 'first' : 'second' },
            },
          }),
        )
      }),
    )
    const { user, chooseAgent, change } = openTab()
    await chooseAgent()
    await waitFor(() => expect(estimate()).toBeEnabled())
    await user.click(estimate())
    await screen.findByRole('alertdialog')
    await user.click(consent('paid'))
    await user.click(consent('external'))
    await user.click(consent('command'))
    expect(confirm()).toBeEnabled()
    await user.click(screen.getByTestId('estimate-baseline-toggle'))
    await waitFor(() =>
      expect(screen.getByTestId('estimate-cost')).toHaveTextContent('$5.73235200'),
    )
    expect(consent('paid')).not.toBeChecked()
    expect(consent('external')).not.toBeChecked()
    expect(consent('command')).not.toBeChecked()
    await user.click(consent('paid'))
    await user.click(role(messages.estimateCancel))
    await user.selectOptions(screen.getByTestId('agent-grader-model'), 'text_fallback')
    await waitFor(() => expect(estimate()).toBeEnabled())
    await user.click(estimate())
    expect(await screen.findByRole('alertdialog')).toHaveTextContent('OpenAI · second')
    expect(consent('paid')).not.toBeChecked()
    await user.click(consent('paid'))
    change(true, 'new-revision')
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
  })

  it.each(['grader', 'runner', 'case', 'repeat', 'method', 'comparison'] as const)(
    'ignores the late estimate when the selected %s changes and requires all three consents again',
    async (change) => {
      const { user, chooseAgent } = openTab()
      await chooseAgent()
      await waitFor(() => expect(estimate()).toBeEnabled())
      await user.click(estimate())
      await screen.findByRole('alertdialog')
      for (const key of ['paid', 'external', 'command']) await user.click(consent(key))
      expect(confirm()).toBeEnabled()
      await user.click(role(messages.estimateCancel))
      const ready = Promise.withResolvers<void>()
      const response = Promise.withResolvers<Response>()
      server.use(
        http.post(endpoint, () => {
          ready.resolve()
          return response.promise
        }),
      )
      await user.click(estimate())
      await ready.promise
      if (change === 'grader' || change === 'runner')
        await user.selectOptions(screen.getByTestId('agent-' + change + '-model'), 'text_fallback')
      if (change === 'case') await user.click(item(1))
      if (change === 'repeat') await user.selectOptions(screen.getByTestId('agent-repeats'), '2')
      if (change === 'method') {
        await user.click(screen.getByRole('radio', { name: messages.agent.answer }))
        await chooseAgent()
      }
      if (change === 'comparison')
        await user.click(screen.getByRole('checkbox', { name: messages.agent.compare }))
      await act(async () => response.resolve(HttpResponse.json(quote())))
      await waitFor(() => expect(estimate()).toBeEnabled())
      expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
      const indexes = change === 'case' ? [0, 2] : [0, 1, 2]
      const count = change === 'repeat' ? 2 : 1
      const baseline = change !== 'comparison'
      server.use(
        http.post(endpoint, () =>
          HttpResponse.json(
            quote({
              quote_id: 'revised',
              case_indexes: indexes,
              case_count: indexes.length,
              max_trials: indexes.length * count * (baseline ? 2 : 1),
              uses_baseline_comparison: baseline,
              maximum_usd: '8.40000000',
            }),
          ),
        ),
      )
      await user.click(estimate())
      await screen.findByRole('alertdialog')
      expect(screen.getByTestId('estimate-cost')).toHaveTextContent('$8.40000000')
      for (const key of ['paid', 'external', 'command']) expect(consent(key)).not.toBeChecked()
      expect(confirm()).toBeDisabled()
    },
  )

  it.each([
    [
      'expired',
      () => HttpResponse.json(quote({ expires_at: '2000-01-01T00:00:00Z' })),
      messages.agent.failures.quote_expired,
    ],
    [
      'changed',
      () => HttpResponse.json(quote({ case_indexes: [2, 7] })),
      messages.agent.failures.quote_changed,
    ],
    [
      'wrong price format',
      () => HttpResponse.json(quote({ maximum_usd: '1e4' })),
      messages.agent.failures.quote_changed,
    ],
    [
      'wrong comparison',
      () => HttpResponse.json(quote({ uses_baseline_comparison: false })),
      messages.agent.failures.quote_changed,
    ],
    [
      'wrong trial count',
      () => HttpResponse.json(quote({ max_trials: 2 })),
      messages.agent.failures.quote_changed,
    ],
    [
      'missing role mapping',
      () => HttpResponse.json(quote({ slot_models: null })),
      messages.agent.failures.quote_changed,
    ],
    [
      'runner changed',
      () => HttpResponse.json(quote({ runner_model: 'revised' })),
      messages.agent.failures.quote_changed,
    ],
    [
      'missing grader',
      () =>
        HttpResponse.json(
          quote({
            slot_models: { agent: { provider: 'anthropic', model_name: 'example-runner' } },
          }),
        ),
      messages.agent.failures.quote_changed,
    ],
    ['budget', () => fail(422, 'budget_exceeded'), messages.agent.failures.budget],
    [
      'full queue',
      () => fail(409, 'SKILL_EVALUATION_QUEUE_FULL'),
      messages.agent.failures.queue_full,
    ],
    ['unknown', () => fail(422, 'internal-opaque'), messages.agent.failures.quote_error],
  ] as const)(
    'blocks consent for %s responses without leaking backend errors',
    async (_name, reply, expected) => {
      server.use(http.post(endpoint, reply))
      const { user, chooseAgent } = openTab()
      await chooseAgent()
      await waitFor(() => expect(estimate()).toBeEnabled())
      await user.click(estimate())
      expect(await screen.findByRole('alert')).toHaveTextContent(expected)
      expect(screen.queryByTestId('consent-paid')).not.toBeInTheDocument()
      expect(document.body).not.toHaveTextContent('internal')
    },
  )

  it('accepts a smaller selection only after a fresh quote when the budget is too low', async () => {
    server.use(
      http.post(endpoint, async ({ request }) => {
        const body = await request.json()
        if (
          !body ||
          typeof body !== 'object' ||
          !('case_indexes' in body) ||
          !Array.isArray(body.case_indexes) ||
          body.case_indexes.length > 2
        )
          return fail(422, 'budget_exceeded')
        return HttpResponse.json(
          quote({
            case_count: 2,
            case_indexes: body.case_indexes,
            max_trials: 4,
            maximum_usd: '7.29907200',
            quote_id: 'smaller',
          }),
        )
      }),
    )
    const { user, chooseAgent } = openTab()
    await chooseAgent()
    await waitFor(() => expect(estimate()).toBeEnabled())
    await user.click(estimate())
    expect(await screen.findByRole('alert')).toHaveTextContent(messages.agent.failures.budget)
    await user.click(item(1))
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    await user.click(estimate())
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('사례 1, 사례 3')
    expect(dialog).toHaveTextContent('$7.29907200')
    expect(dialog).not.toHaveTextContent('$11.46470400')
    expect(confirm()).toBeDisabled()
  })

  describe.each(['ko', 'en'] as const)('%s availability guidance', (locale) => {
    it.each([
      ['agent_evaluation_disabled', 'agent_disabled'],
      ['evaluation_disabled', 'evaluation_disabled'],
      ['no_script', 'no_script'],
      ['unsupported_skill', 'unsupported_skill'],
      ['credential_required', 'credential_required'],
      ['network_required', 'network_required'],
      ['permission_required', 'permission_required'],
      ['approval_required', 'approval_required'],
      ['sandbox_unavailable', 'sandbox_unavailable'],
      ['grader_unavailable', 'grader_unavailable'],
      ['model_unavailable', 'model_unavailable'],
      ['agent_tools_unsupported', 'agent_tools_unsupported'],
      ['unknown_price', 'pricing_unavailable'],
      ['unknown_limit', 'pricing_unavailable'],
      ['unrecognized-internal-value', 'unavailable'],
    ] as const)(
      'connects %s to its reason and remedy without enabling a paid action',
      async (code, key) => {
        server.use(
          http.get(base + '/agent-availability', () =>
            HttpResponse.json({
              available: false,
              reason_code: code,
              grader_model_id: 'text_primary',
            }),
          ),
        )
        const { user } = openTab({ locale })
        const a = (locale === 'ko' ? messages : english).agent
        const choice = await screen.findByRole('radio', { name: a.run })
        await user.click(choice)
        await waitFor(() =>
          expect(choice).toHaveAccessibleDescription(expect.stringContaining(a.failures[key])),
        )
        expect(estimate()).toBeDisabled()
        expect(role(a.checkAgain)).toBeEnabled()
        expect(document.body).not.toHaveTextContent(code)
      },
    )
  })

  it('drops consents when the company withdraws agent availability and requires a new quote after recovery', async () => {
    let available = true
    server.use(
      http.get(base + '/agent-availability', () =>
        HttpResponse.json({
          available,
          reason_code: available ? null : 'agent_evaluation_disabled',
          grader_model_id: 'text_primary',
        }),
      ),
    )
    const { user, client, chooseAgent } = openTab()
    await chooseAgent()
    await waitFor(() => expect(estimate()).toBeEnabled())
    await user.click(estimate())
    await screen.findByRole('alertdialog')
    for (const type of ['paid', 'external', 'command']) await user.click(consent(type))
    expect(confirm()).toBeEnabled()
    available = false
    await act(async () => {
      await client.invalidateQueries({
        queryKey: skillEvaluationKeys.availability(
          scope,
          'skill',
          'hash',
          'text_primary',
          'text_primary',
        ),
      })
    })
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(screen.getByRole('radio', { name: messages.agent.run })).toHaveAccessibleDescription(
      expect.stringContaining(messages.agent.failures.agent_disabled),
    )
    expect(estimate()).toBeDisabled()
    available = true
    await user.click(role(messages.agent.checkAgain))
    await waitFor(() => expect(estimate()).toBeEnabled())
    await user.click(estimate())
    await screen.findByRole('alertdialog')
    for (const type of ['paid', 'external', 'command']) expect(consent(type)).not.toBeChecked()
  })

  it('keeps keyboard focus when a retry still leaves the agent unavailable', async () => {
    const unavailable = (reason_code: string) =>
      HttpResponse.json({ available: false, reason_code, grader_model_id: 'text_primary' })
    server.use(http.get(base + '/agent-availability', () => unavailable('model_unavailable')))
    const { user, chooseAgent } = openTab()
    await chooseAgent()
    const retry = await screen.findByRole('button', { name: messages.agent.checkAgain })
    const reply = Promise.withResolvers<Response>()
    server.use(http.get(base + '/agent-availability', () => reply.promise))
    retry.focus()
    await user.keyboard('{Enter}')
    try {
      await waitFor(() => expect(retry).toHaveAttribute('aria-disabled', 'true'))
      expect(retry).toHaveFocus()
      expect(estimate()).toBeDisabled()
    } finally {
      reply.resolve(unavailable('sandbox_unavailable'))
    }
    await screen.findByText(messages.agent.failures.sandbox_unavailable)
    expect(role(messages.agent.checkAgain)).toHaveFocus()
    expect(retry).not.toHaveAttribute('aria-disabled', 'true')
    expect(estimate()).toBeDisabled()
  })

  it('leaves the unavailable option discoverable with a keyboard and permits retry', async () => {
    let available = false
    server.use(
      http.get(base + '/agent-availability', () =>
        HttpResponse.json({
          available,
          reason_code: available ? null : 'sandbox_unavailable',
          grader_model_id: 'text_primary',
        }),
      ),
    )
    const { user } = openTab()
    const first = await screen.findByRole('radio', { name: messages.agent.answer })
    first.focus()
    await user.keyboard('{ArrowRight}')
    const selected = screen.getByRole('radio', { name: messages.agent.run })
    expect(selected).toBeChecked()
    expect(selected).toHaveFocus()
    await waitFor(() =>
      expect(selected).toHaveAccessibleDescription(
        expect.stringContaining(messages.agent.failures.sandbox_unavailable),
      ),
    )
    expect(estimate()).toBeDisabled()
    available = true
    await user.click(role(messages.agent.checkAgain))
    await waitFor(() => expect(estimate()).toBeEnabled())
  })
  it('keeps the agent option and a readable reason when evaluation is disabled, without offering an executable action', async () => {
    const { chooseAgent } = openTab({ mode: 'disabled' })
    await chooseAgent()
    expect(screen.getByRole('radio', { name: messages.agent.run })).toHaveAccessibleDescription(
      expect.stringContaining(messages.agent.failures.evaluation_disabled),
    )
    expect(estimate()).toBeDisabled()
    expect(screen.queryByTestId('agent-case-0')).not.toBeInTheDocument()
  })

  it('keeps answer-only fields out of agent estimates when switching methods', async () => {
    const { user, chooseAgent } = openTab()
    let body: unknown
    server.use(
      http.post(endpoint, async ({ request }) => {
        body = await request.json()
        return HttpResponse.json(quote({ max_trials: 18 }))
      }),
    )
    await user.click(await screen.findByRole('checkbox', { name: intake.triggerOnly }))
    await chooseAgent()
    await user.selectOptions(screen.getByTestId('agent-repeats'), '3')
    await waitFor(() => expect(estimate()).toBeEnabled())
    await user.click(estimate())
    await screen.findByRole('alertdialog')
    expect(body).toEqual({
      version: 2,
      kind: 'agent',
      case_indexes: [0, 1, 2],
      repeats: 3,
      baseline_comparison: true,
      grader_model_id: 'text_primary',
    })
  })

  it.each([
    ['matching amount', 0.04, true, '0.04000000', null],
    ['same amount at eight decimals', 0.0400000001, true, '0.04', null],
    ['unavailable pricing', 0.0042, undefined, '0.04', null],
    ['zero estimate', 0, true, '0.04', '$0.00'],
    ['small estimate', 0.00000001, true, '0.04000000', '$0.00000001'],
  ] as const)(
    'preserves the exact answer ceiling and consent for %s',
    async (_, amount, priced, maximum, expected) => {
      const data = quote({
        ...answer,
        estimated_cost_usd: amount,
        pricing_available: priced,
        maximum_usd: maximum,
      })
      server.use(http.post(endpoint, () => HttpResponse.json(data)))
      const { user } = openTab()
      await user.click(await screen.findByTestId('answer-estimate'))
      const dialog = within(await screen.findByRole('alertdialog'))
      expect(dialog.getByText(messages.agent.maxCost).nextElementSibling?.textContent).toBe(
        '$' + maximum,
      )
      expect(consent('paid')).toHaveAccessibleName(expect.stringContaining(maximum + ' USD'))
      expect(dialog.getByTestId('estimate-cost').textContent).toBe(expected ?? '$' + maximum)
      if (expected) {
        expect(dialog.getByText(messages.estimateCost).nextElementSibling?.textContent).toBe(
          expected,
        )
      } else {
        expect(dialog.queryByText(messages.estimateCost)).not.toBeInTheDocument()
      }
    },
  )

  it('blocks an answer quote with a known estimate but no ceiling', async () => {
    server.use(
      http.post(endpoint, () => HttpResponse.json(quote({ ...answer, maximum_usd: null }))),
    )
    const { user } = openTab()
    await user.click(await screen.findByTestId('answer-estimate'))
    const dialog = within(await screen.findByRole('alertdialog'))
    expect(dialog.getByRole('alert')).toHaveTextContent(intake.quoteError)
    expect(dialog.queryByTestId('consent-paid')).not.toBeInTheDocument()
    expect(confirm()).toBeDisabled()
  })

  it('requires only the answer consents for quoted answer evaluations', async () => {
    const data = quote({ ...answer, estimated_cost_usd: 0.0231, maximum_usd: '0.04' })
    const cheaper = {
      ...data,
      quote_id: 'no-baseline',
      estimated_cost_usd: 0.0154,
      uses_baseline_comparison: false,
    }
    let body: unknown
    server.use(
      http.post(endpoint, async ({ request }) => {
        const options = await request.json()
        const baselineOff =
          options &&
          typeof options === 'object' &&
          'baseline_comparison' in options &&
          options.baseline_comparison === false
        return HttpResponse.json(baselineOff ? cheaper : data)
      }),
      http.post(runs, async ({ request }) => {
        body = await request.json()
        return HttpResponse.json(
          agentRun({
            kind: 'answer',
            id: 'answer',
            status: 'queued',
            started_at: null,
            completed_at: null,
          }),
          { status: 201 },
        )
      }),
    )
    const { user } = openTab()
    await user.click(await screen.findByTestId('answer-estimate'))
    await screen.findByRole('alertdialog')
    expect(screen.getByTestId('estimate-cost').textContent).toBe('$0.0231')
    expect(screen.getByText(messages.agent.maxCost).nextElementSibling?.textContent).toBe('$0.04')
    expect(consent('paid')).toHaveAccessibleName(expect.stringContaining('0.04 USD'))
    await user.click(consent('paid'))
    await user.click(screen.getByTestId('estimate-baseline-toggle'))
    await waitFor(() => expect(screen.getByTestId('estimate-cost').textContent).toBe('$0.0154'))
    expect(screen.getByText(messages.agent.maxCost).nextElementSibling?.textContent).toBe('$0.04')
    expect(consent('paid')).toHaveAccessibleName(expect.stringContaining('0.04 USD'))
    expect(consent('paid')).not.toBeChecked()
    expect(screen.queryByTestId('consent-command')).not.toBeInTheDocument()
    expect(confirm()).toBeDisabled()
    await user.click(consent('paid'))
    expect(confirm()).toBeDisabled()
    await user.click(consent('external'))
    await user.click(confirm())
    await waitFor(() =>
      expect(body).toMatchObject({
        version: 2,
        paid_consent: true,
        external_consent: true,
        quote_id: cheaper.quote_id,
        baseline_comparison: false,
        budget_usd: cheaper.maximum_usd,
      }),
    )
    expect(body).not.toHaveProperty('command_consent')
    expect(body).not.toHaveProperty('case_indexes')
  })
})
