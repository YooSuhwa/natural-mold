import { QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { NextIntlClientProvider } from 'next-intl'
import type { ReactNode } from 'react'

import { organizationQueryKeys } from '@/lib/query-keys/organizations'
import type {
  SkillEvaluationRun,
  SkillEvaluationRunEstimate,
  SkillEvaluationSet,
  SkillEvaluationTrial,
} from '@/lib/types/skill-evaluation'
import en from '../../../../messages/en.json'
import ko from '../../../../messages/ko.json'
import { server } from '../../../../tests/setup'
import { createTestQueryClient, render, screen, userEvent } from '../../../../tests/test-utils'
import { SkillEvaluationTab } from '../skill-evaluation-tab'

export const base = '*/api/skills/skill/evaluations'
export const runs = base + '/set/runs'
export const scope = ['tenant', 'org', 'user-1', true] as const
export const messages = ko.skill.detailDialog.evaluation
export const english = en.skill.detailDialog.evaluation
export const intake = ko.skill.intake

export const evaluationSet: SkillEvaluationSet = {
  id: 'set',
  skill_id: 'skill',
  name: 'sales-2026',
  created_at: '2026-12-26T10:00:00Z',
  updated_at: '2026-12-26T10:00:00Z',
  evals: Array.from({ length: 8 }, (_, i) => ({
    input: 'sample-' + (i + 1),
    expected: 'report.csv',
    expected_skill: i === 5 ? null : 'sales',
    metadata: { trace: i },
  })),
  expectations_schema_version: 2,
  source_kind: 'manual',
}

export function agentRun(changes: Partial<SkillEvaluationRun> = {}): SkillEvaluationRun {
  const now = new Date().toISOString()
  return {
    id: 'run',
    skill_id: 'skill',
    evaluation_set_id: 'set',
    kind: 'agent',
    status: 'completed',
    skill_version: '1.4',
    runner_model: 'example-model',
    case_indexes: [2, 7],
    repeats: 1,
    baseline_comparison: true,
    max_trials: 4,
    completed_trials: 4,
    unmeasured_trials: 0,
    summary: {
      case_count: 2,
      passed_count: 1,
      failed_count: 1,
      pass_rate: 0.5,
      status: 'insufficient',
    },
    benchmark: {
      requested: 2,
      valid: 2,
      status: 'insufficient',
      with_rate: 0.5,
      without_rate: 0,
      lift: 0.5,
    },
    case_results: [
      { case_index: 2, with_skill_pass_rate: 1, without_skill_pass_rate: 0 },
      { case_index: 7, with_skill_pass_rate: 0, without_skill_pass_rate: 0 },
    ],
    usage: {
      measured: true,
      tokens_measured: true,
      model_calls: 11,
      tokens_in: 45900,
      tokens_out: 2650,
      exact_cost_usd: '0.17745000',
    },
    created_at: now,
    updated_at: now,
    started_at: now,
    completed_at: now,
    ...changes,
  }
}

export function trial(changes: Partial<SkillEvaluationTrial> = {}): SkillEvaluationTrial {
  return {
    id: 'trial',
    run_id: 'run',
    case_index: 2,
    repeat_index: 0,
    arm: 'with_skill',
    status: 'completed',
    reason_code: null,
    passed: true,
    scores: {
      skill_execution: 0.975,
      skill_efficiency: 1,
      security: 1,
      activation: 1,
      script_execution: 1,
      workflow_order: 1,
      error_recovery: 0.5,
    },
    checks: [
      { check_index: 0, applicable: true, passed: true },
      { check_index: 1, applicable: false, passed: null },
    ],
    goal_met: 1,
    tokens_in: 17000,
    tokens_out: 1200,
    cost_usd: '0.06900000',
    model_calls: 4,
    command_count: 1,
    duration_ms: 42000,
    record_status: 'available',
    created_at: new Date().toISOString(),
    ...changes,
  }
}

export function quote(
  changes: Partial<SkillEvaluationRunEstimate> = {},
): SkillEvaluationRunEstimate {
  return {
    kind: 'agent',
    case_indexes: [0, 1, 2],
    case_count: 3,
    max_trials: 6,
    max_steps: 10,
    max_model_calls: 72,
    maximum_usd: '11.46470400',
    trial_timeout_seconds: 600,
    timeout_seconds: 3600,
    requires_command_consent: true,
    quote_id: 'quote',
    expires_at: new Date(Date.now() + 900000).toISOString(),
    revision_id: 'revision',
    provider: 'anthropic',
    runner_model: 'example-runner',
    model_call_count: 66,
    estimated_seconds: 330,
    estimated_cost_usd: 11.464704,
    pricing_available: true,
    uses_baseline_comparison: true,
    slot_models: {
      agent: { provider: 'anthropic', model_name: 'example-runner' },
      grade: { provider: 'anthropic', model_name: 'example-runner' },
    },
    ...changes,
  }
}

export function fail(status: number, code = 'unknown') {
  return HttpResponse.json({ error: { code, message: 'internal failure, hide me' } }, { status })
}

export function prepare() {
  window.history.replaceState(null, '')
  server.use(
    http.get('*/api/me/organizations', () =>
      HttpResponse.json([{ id: 'org', tenant_id: 'tenant', is_active: true }]),
    ),
    http.post('*/api/auth/refresh', () => fail(401)),
    http.get('*/api/skill-intakes/capabilities', () =>
      HttpResponse.json({ mode: 'enforce', stopped: false, evaluation_enabled: true }),
    ),
    http.get('*/api/skills/skill/inspection', () =>
      HttpResponse.json({ hold_state: 'active', keyword_preview: [] }),
    ),
    http.get(base, () => HttpResponse.json([evaluationSet])),
    http.get(base + '/version-stats', () => HttpResponse.json([])),
    http.get(base + '/agent-availability', ({ request }) => {
      const query = new URL(request.url).searchParams
      return HttpResponse.json({
        available: true,
        reason_code: null,
        grader_model_id: query.get('grader_model_id'),
        runner_model_id: query.get('runner_model_id'),
      })
    }),
    http.get(base + '/:id/runs', () => HttpResponse.json([])),
    http.post(base + '/set/estimate', () => HttpResponse.json(quote())),
    http.get(runs + '/:run/trials', () => HttpResponse.json([])),
    http.get(runs + '/:run/case-feedback', () => HttpResponse.json([])),
  )
}

export function withRuns(agent: SkillEvaluationRun[], answer: SkillEvaluationRun[] = []) {
  server.use(
    http.get(base, () =>
      HttpResponse.json([
        { ...evaluationSet, latest_run: answer[0] ?? null, latest_agent_run: agent[0] ?? null },
      ]),
    ),
    http.get(runs, ({ request }) =>
      HttpResponse.json(new URL(request.url).searchParams.get('kind') === 'agent' ? agent : answer),
    ),
  )
}

export function openTab({
  canEdit = true,
  locale = 'ko',
  hash = 'hash',
  mode = 'quoted',
}: {
  readonly canEdit?: boolean
  readonly locale?: 'ko' | 'en'
  readonly hash?: string
  readonly mode?: 'quoted' | 'disabled'
} = {}) {
  const client = createTestQueryClient()
  const user = userEvent.setup()
  function wrap(content: ReactNode, language: 'ko' | 'en') {
    return (
      <QueryClientProvider client={client}>
        <NextIntlClientProvider locale={language} messages={language === 'en' ? en : ko}>
          {content}
        </NextIntlClientProvider>
      </QueryClientProvider>
    )
  }
  function tab(editing: boolean, revision: string, language = locale, accessPending = false) {
    return wrap(
      <SkillEvaluationTab
        skillId="skill"
        slug="sales"
        canEdit={editing}
        accessPending={accessPending}
        evaluationMode={mode}
        skillContentHash={revision}
      />,
      language,
    )
  }
  const rendered = render(tab(canEdit, hash))
  return {
    user,
    client,
    unmount: rendered.unmount,
    checkingAccess: () => rendered.rerender(tab(false, hash, locale, true)),
    change: (editing: boolean, revision: string = hash) =>
      rendered.rerender(tab(editing, revision)),
    changeLanguage: (language: 'ko' | 'en') => rendered.rerender(tab(canEdit, hash, language)),
    switchTenant: () =>
      client.setQueryData(organizationQueryKeys.mine, [
        { id: 'org', tenant_id: 'different', is_active: true },
      ]),
    switchOrganization: () =>
      client.setQueryData(organizationQueryKeys.mine, [
        { id: 'another', tenant_id: 'tenant', is_active: true },
      ]),
    async chooseAgent() {
      await user.click(await screen.findByRole('radio', { name: messages.agent.run }))
    },
  }
}
