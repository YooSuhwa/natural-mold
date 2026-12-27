import { createHash } from 'node:crypto'
import { existsSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import path from 'node:path'

import { button, install, responseTo, visible } from './skill-evaluation-shared.mjs'

const runner = 'gpt-4o-mini'
const grader = 'gpt-4.1-mini'
const cases = [2, 7]

function evaluation({ page, messages, setId }) {
  const card = page.getByTestId('evaluation-set-' + setId)
  const dialog = page.getByRole('alertdialog')
  const t = messages.skill.detailDialog.evaluation
  return { card, dialog, t, submit: button(dialog, t.estimateConfirm) }
}

async function confirm(ctx, kind, before, after) {
  const { expect, step } = ctx
  const { dialog, submit } = evaluation(ctx)
  await expect(dialog).toHaveCSS('opacity', '1', visible)
  const items = kind === 'agent' ? ['paid', 'external', 'command'] : ['paid', 'external']
  for (const item of items) {
    const consent = dialog.getByTestId('consent-' + item)
    await expect(consent).not.toBeChecked(visible)
    await expect(consent).toHaveAccessibleName(/.+/, visible)
  }
  if (kind === 'answer') await expect(dialog.getByTestId('consent-command')).toHaveCount(0)
  await expect(submit).toBeDisabled()
  if (before) await step(before)
  for (const item of items) {
    await expect(submit).toBeDisabled()
    const consent = dialog.getByTestId('consent-' + item)
    await consent.press('Space')
    await expect(consent).toBeChecked()
  }
  await expect(submit).toBeEnabled()
  if (after) await step(after)
}

async function quote(ctx, splitModels) {
  const { expect, route, revisionId } = ctx
  const { card, dialog } = evaluation(ctx)
  const role = splitModels ? 'text_fallback' : 'text_primary'
  const graderModel = card.getByTestId('agent-grader-model')
  await graderModel.selectOption(role)
  await expect(graderModel).toHaveValue(role, visible)
  await expect(card.getByTestId('agent-runner-model')).toHaveValue('text_primary', visible)
  const response = await responseTo(
    ctx,
    card.getByTestId('agent-estimate'),
    'POST',
    route + '/estimate',
    200,
  )
  const request = response.request().postDataJSON()
  expect(request).toEqual({
    version: 2,
    kind: 'agent',
    case_indexes: cases,
    repeats: 1,
    baseline_comparison: true,
    ...(splitModels ? { runner_model_id: 'text_primary' } : {}),
    grader_model_id: role,
  })
  const estimate = await response.json()
  const gradeModel = splitModels ? grader : runner
  expect(estimate).toMatchObject({
    kind: 'agent',
    case_indexes: cases,
    revision_id: revisionId,
    case_count: 2,
    max_trials: 4,
    max_steps: 10,
    max_model_calls: 48,
    uses_baseline_comparison: true,
    requires_command_consent: true,
    pricing_available: true,
    maximum_usd: splitModels ? '7.29907200' : '7.64313600',
    provider: 'openai',
    runner_model: runner,
    slot_models: {
      agent: { provider: 'openai', model_name: runner },
      grade: { provider: 'openai', model_name: gradeModel },
    },
  })
  await expect(dialog.getByTestId('estimate-baseline-toggle')).toBeChecked(visible)
  const labels = cases.map((index) =>
    ctx.messages.skill.detailDialog.evaluation.agent.case.replace('{number}', String(index + 1)),
  )
  for (const value of [estimate.maximum_usd, runner, gradeModel, ...labels]) {
    await expect(dialog).toContainText(value, visible)
  }
  return { estimate, request }
}

async function start(ctx, kind, quote) {
  const { expect, route, setId, skillId } = ctx
  const { submit, dialog } = evaluation(ctx)
  const { estimate, request } = quote
  const response = await responseTo(ctx, submit, 'POST', route + '/runs', 201)
  expect(response.request().postDataJSON()).toEqual({
    ...request,
    quote_id: estimate.quote_id,
    budget_usd: estimate.maximum_usd,
    expires_at: estimate.expires_at,
    paid_consent: true,
    external_consent: true,
    ...(kind === 'agent' ? { command_consent: true } : {}),
  })
  const run = await response.json()
  expect(run).toMatchObject({ skill_id: skillId, evaluation_set_id: setId, kind })
  await expect(dialog).toBeHidden(visible)
  return run.id
}

async function startAgent(ctx, first) {
  const { step, expect } = ctx
  const { card, dialog, t } = evaluation(ctx)
  const type = card.getByRole('radio', { name: t.agent.run, exact: true })
  await type.press('Space')
  await expect(type).toBeChecked(visible)
  await expect(card.getByTestId('agent-repeats')).toHaveValue('1', visible)
  const runnerModel = card.getByTestId('agent-runner-model')
  await expect(runnerModel).toHaveValue('text_primary', visible)
  if (first) {
    await runnerModel.selectOption('text_fallback')
    await expect(runnerModel).toHaveValue('text_fallback', visible)
    await runnerModel.selectOption('text_primary')
    await expect(runnerModel).toHaveValue('text_primary', visible)
  }
  for (let index = 0; index < ctx.evals.length; index++) {
    const item = card.getByTestId('agent-case-' + index)
    const initiallySelected = index < 3
    await expect(item).toBeChecked({ ...visible, checked: initiallySelected })
    if (initiallySelected !== cases.includes(index)) await item.press('Space')
    await expect(item).toBeChecked({ checked: cases.includes(index) })
  }
  let previous
  if (first) {
    await step('selected-cases')
    previous = await quote(ctx, false)
    await confirm(ctx, 'agent', null, 'shared-model-consent')
    await button(dialog, t.estimateCancel).click()
    await expect(dialog).toBeHidden(visible)
  }
  const split = await quote(ctx, true)
  if (first) expect(split.estimate.quote_id).not.toBe(previous.estimate.quote_id)
  await confirm(
    ctx,
    'agent',
    first ? 'separate-model-quote' : 'second-agent-quote',
    first ? 'three-consents' : null,
  )
  return start(ctx, 'agent', split)
}

function calls({ state }) {
  const file = path.join(state.WORK, 'model-calls.jsonl')
  if (!existsSync(file)) return []
  return readFileSync(file, 'utf8')
    .split('\n')
    .filter(Boolean)
    .map((line) => JSON.parse(line))
}

async function byId({ api, route }, kind, id) {
  const runs = await api.get(route + '/runs?kind=' + kind)
  return runs.find((run) => run.id === id)
}

function verifyCharges(ctx, run) {
  const { expect } = ctx
  const ledger = calls(ctx)
  const agents = ledger.filter((row) => row.role === 'agent')
  const grades = ledger.filter((row) => row.role === 'grade')
  expect(agents.length).toBeGreaterThan(0)
  expect(grades).toHaveLength(run.completed_trials)
  for (const row of ledger) {
    const isGrade = row.role === 'grade'
    expect(row).toEqual({
      role: isGrade ? 'grade' : 'agent',
      model: isGrade ? grader : runner,
      marked: isGrade,
      blocked: false,
    })
  }
  const units = agents.length * 60_000 + grades.length * 20_000
  expect(run.usage).toMatchObject({
    measured: true,
    tokens_measured: true,
    model_calls: ledger.length,
    tokens_in: 100 * ledger.length,
    tokens_out: 20 * ledger.length,
    exact_cost_usd: (units / 100_000_000).toFixed(8),
  })
}

async function reloadWhileRunning(ctx) {
  const { page, expect, step, state } = ctx
  const region = page.getByTestId('agent-run-detail')
  const pending = path.join(state.WORK, 'reload-pending')
  writeFileSync(pending, '')
  try {
    const id = await startAgent(ctx, true)
    await expect(region).toHaveAttribute('data-run-id', id, visible)
    await expect(region).toHaveAttribute('data-status', 'running', visible)
    await region.scrollIntoViewIfNeeded()
    await step('submitted')
    await page.reload()
    await expect(region).toHaveAttribute('data-run-id', id, visible)
    await expect(region).toHaveAttribute('data-status', 'running', visible)
    await expect(page.getByTestId('evaluation-history-' + id)).toContainText(
      evaluation(ctx).t.status.running,
      visible,
    )
    await region.scrollIntoViewIfNeeded()
    await step('running-after-reload')
    return id
  } finally {
    rmSync(pending)
  }
}

async function checkMissingFile(ctx, routeTrials, trial, screenshot) {
  const { expect, locale, page, step } = ctx
  const { agent } = evaluation(ctx).t
  const item = page.getByTestId('trial-' + trial.id)
  const toggle = item.getByTestId('trial-record-' + trial.id)
  const withSkill = trial.arm === 'with_skill'
  const missing = locale === 'en' ? 'The sales file is missing.' : '매출 파일이 없습니다.'
  const heading = agent.trial
    .replace('{number}', String(trial.case_index + 1))
    .replace('{repeat}', '1')
    .replace('{arm}', agent[trial.arm])
  await expect(item.getByRole('heading', { name: heading, exact: true })).toBeVisible(visible)
  await expect(item.getByText(agent.trialStatus.failed, { exact: true })).toBeVisible(visible)
  await expect(item).toContainText(locale === 'en' ? '0 commands' : '명령 0회', visible)
  const checks = item.getByRole('list', { name: agent.checkList })
  await expect(checks).toContainText(
    agent.goal.replace('{value}', agent.trialStatus.failed),
    visible,
  )
  const response = await responseTo(ctx, toggle, 'GET', routeTrials + '/' + trial.id, 200)
  expect(response.headers()['cache-control']).toContain('no-store')
  const detail = await response.json()
  expect(detail).toMatchObject({
    id: trial.id,
    run_id: trial.run_id,
    case_index: trial.case_index,
    arm: trial.arm,
    passed: false,
    command_count: 0,
    record_status: 'available',
    files: [],
    grade: { goal_met: 0, reason: missing },
  })
  for (const index of [0, 1, 2]) {
    const applicable = index === 0 || withSkill
    expect(detail.checks).toContainEqual({
      check_index: index,
      applicable,
      passed: applicable ? false : null,
    })
    const verdict = applicable ? agent.trialStatus.failed : agent.trialStatus.na
    const label = agent.check.replace('{number}', String(index + 1)).replace('{value}', verdict)
    await expect(checks.getByText(label, { exact: true })).toBeVisible(visible)
  }
  const pathRead = withSkill ? '/workspace/skills/sales-report/SKILL.md' : '/inputs/sales-3.csv'
  const tools = detail.record.steps.flatMap((row) => row.tool_calls ?? [])
  expect(tools.find((call) => call.function_name === 'read_file')?.arguments).toMatchObject({
    file_path: pathRead,
  })
  expect(tools.some((call) => call.function_name === 'execute')).toBe(false)
  expect(JSON.stringify(detail.record)).not.toContain('monthly-ledger-grading-note')
  if (!withSkill) expect(JSON.stringify(detail.record)).not.toContain('/skills/')
  await expect(item.getByText(missing, { exact: true })).toBeVisible(visible)
  await expect(item).toContainText(pathRead, visible)
  await expect(item.getByRole('heading', { name: agent.files, exact: true })).toHaveCount(0)
  await item.evaluate((element) => element.scrollIntoView({ block: 'start' }))
  await step(screenshot)
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'false', visible)
}

async function results(ctx, id) {
  const { page, api, route, expect, step } = ctx
  const { card, t } = evaluation(ctx)
  const region = page.getByTestId('agent-run-detail')
  await expect(region).toHaveAttribute('data-status', /^(completed|failed|cancelled)$/, {
    timeout: 360_000,
  })
  await expect(region).toHaveAttribute('data-run-id', id, visible)
  await expect(region).toHaveAttribute('data-status', 'completed', visible)
  await expect(
    card.getByText(`${t.agent.run} · ${t.status.completed}`, { exact: true }),
  ).toBeVisible(visible)
  await expect(page.getByTestId('evaluation-history-' + id)).toContainText(
    t.status.completed,
    visible,
  )
  const run = await byId(ctx, 'agent', id)
  expect(run).toMatchObject({
    kind: 'agent',
    status: 'completed',
    case_indexes: cases,
    completed_trials: 4,
    unmeasured_trials: 0,
    summary: { case_count: 2, passed_count: 1, failed_count: 1, pass_rate: 0.5 },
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
  })
  verifyCharges(ctx, run)
  const routeTrials = route + '/runs/' + id + '/trials'
  const trials = await api.get(routeTrials)
  expect(trials).toHaveLength(run.completed_trials)
  expect(JSON.stringify(trials)).not.toMatch(
    /monthly-ledger-grading-note|report\.csv|scripts\/report\.py/,
  )
  let passed
  for (const index of cases) {
    for (const arm of ['with_skill', 'without_skill']) {
      const trial = trials.find((item) => item.case_index === index && item.arm === arm)
      const success = index === 2 && arm === 'with_skill'
      expect(trial).toMatchObject({
        run_id: id,
        repeat_index: 0,
        status: 'completed',
        record_status: 'available',
        passed: success,
        command_count: success ? 1 : 0,
        goal_met: Number(success),
      })
      if (success) passed = trial
      await expect(region.getByTestId('trial-' + trial.id)).toBeVisible(visible)
    }
  }
  await expect(region).toContainText(
    ctx.messages.skill.detailDialog.evaluation.agent.sampleSmall,
    visible,
  )
  await region.evaluate((element) => element.scrollIntoView({ block: 'start' }))
  await step('results')
  ctx.page.off('request', ctx.onRequest)
  expect(ctx.openedRecords).toEqual([])
  const recordButton = region.getByTestId('trial-record-' + passed.id)
  const response = await responseTo(ctx, recordButton, 'GET', routeTrials + '/' + passed.id, 200)
  expect(response.headers()['cache-control']).toContain('no-store')
  const detail = await response.json()
  const content = 'total\n180\n'
  expect(detail).toMatchObject({
    record_status: 'available',
    grade: { goal_met: 1 },
    record: { schema_version: 'ATIF-v1.2' },
    files: [
      {
        name: 'report.csv',
        size_bytes: Buffer.byteLength(content),
        sha256: createHash('sha256').update(content).digest('hex'),
      },
    ],
  })
  expect(JSON.stringify(detail.record)).not.toContain('monthly-ledger-grading-note')
  await expect(region).toContainText('report.csv', visible)
  await recordButton.evaluate((element) => element.scrollIntoView({ block: 'start' }))
  await step('trial-record')
  await recordButton.click()
  await expect(recordButton).toHaveAttribute('aria-expanded', 'false', visible)
  const baseline = trials.find((trial) => trial.case_index === 2 && trial.arm === 'without_skill')
  const failed = trials.find((trial) => trial.case_index === 7 && trial.arm === 'with_skill')
  await checkMissingFile(ctx, routeTrials, baseline, 'without-skill-record')
  await checkMissingFile(ctx, routeTrials, failed, 'failed-record')
  return { summary: run.summary, usage: run.usage, files: detail.files, benchmark: run.benchmark }
}

async function feedback(ctx, id) {
  const { page, step, route, expect, api, locale } = ctx
  const { t } = evaluation(ctx)
  const controls = page.getByTestId('case-feedback-7')
  const path = route + '/runs/' + id + '/case-feedback'
  const comment =
    locale === 'en'
      ? 'I agree with the result. The report file is missing.'
      : '결과 파일이 없어 실패로 판단하는 데 동의합니다.'
  await button(controls, t.caseFeedback.commentOpen).click()
  await controls.getByTestId('case-feedback-comment-7').fill(comment)
  await step('feedback')
  const response = await responseTo(
    ctx,
    controls.getByTestId('case-feedback-agree-7'),
    'PUT',
    path,
    200,
  )
  const vote = { case_index: 7, verdict: 'agree', comment }
  expect(response.request().postDataJSON()).toEqual(vote)
  expect(await api.get(path)).toMatchObject([{ run_id: id, ...vote }])
  await page.reload()
  await expect(controls).toContainText(comment, visible)
  await page.emulateMedia({ colorScheme: 'dark' })
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(page.locator('html')).toHaveClass(/\bdark\b/, visible)
  await controls.scrollIntoViewIfNeeded()
  await expect(controls).toBeInViewport(visible)
  await step('saved-feedback-mobile')
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.emulateMedia({ colorScheme: 'light' })
  await expect(page.locator('html')).toHaveClass(/\blight\b/, visible)
  return comment
}

async function waitForModel(ctx, kind) {
  await ctx.expect
    .poll(() => calls(ctx).some((row) => row.blocked && row.role === kind), {
      timeout: 120_000,
      message: kind + ' worker reaches the local model',
    })
    .toBe(true)
}

async function cancel(ctx, kind, id) {
  const { expect, route, page, step } = ctx
  const target = page.getByTestId('cancel-run-' + id)
  const history = page.getByTestId('evaluation-history-' + id)
  const { t } = evaluation(ctx)
  await expect(history).toContainText(
    kind === 'agent' ? t.status.running : t.status.grading,
    visible,
  )
  if (kind === 'answer')
    await expect(page.getByTestId('studio-context-bar')).toContainText(
      ctx.messages.skill.evaluationSummary.status.grading,
      visible,
    )
  await expect(target).toBeEnabled(visible)
  await target.scrollIntoViewIfNeeded()
  await step('cancel-' + kind)
  const response = await responseTo(ctx, target, 'POST', route + '/runs/' + id + '/cancel', 200)
  expect(await response.json()).toMatchObject({ id, kind })
  writeFileSync(path.join(ctx.state.WORK, 'release-' + kind), '')
  await expect
    .poll(async () => (await byId(ctx, kind, id))?.status, { timeout: 90_000 })
    .toBe('cancelled')
  await expect(target).toBeHidden(visible)
  await expect(history).toContainText(t.status.cancelled, visible)
  if (kind === 'answer')
    await expect(page.getByTestId('studio-context-bar')).toContainText(
      ctx.messages.skill.evaluationSummary.status.cancelled,
      visible,
    )
  await step(kind + '-cancelled')
}

async function cancelWithArchive(ctx, kind, id) {
  if (kind !== 'answer') return cancel(ctx, kind, id)
  const { context, expect, messages, page, step } = ctx
  const archive = await context.newPage()
  const problems = []
  archive.on('pageerror', () => problems.push('page error'))
  archive.on('response', (res) => {
    if (res.status() >= 500) problems.push(res.status())
  })
  try {
    await archive.goto(page.url(), { timeout: 120_000 })
    const { intake, evaluationSummary } = messages.skill
    const bar = archive.getByTestId('studio-context-bar')
    const history = archive.getByTestId('evaluation-history-' + id)
    const empty = archive.getByText(intake.emptyArchive, { exact: true })
    const { t } = evaluation(ctx)
    await expect(history).toContainText(t.status.grading, visible)
    await button(archive, intake.archivedSets).click()
    await expect(empty).toBeVisible(visible)
    await expect(bar).toContainText(evaluationSummary.status.grading, visible)
    await step('archive-grading', '', archive.locator('body'))
    await cancel(ctx, kind, id)
    await expect(bar).toContainText(evaluationSummary.status.cancelled, visible)
    await expect(empty).toBeVisible(visible)
    await step('archive-cancelled', '', archive.locator('body'))
    await button(archive, intake.activeSets).click()
    await expect(history).toContainText(t.status.cancelled, visible)
    expect(problems).toEqual([])
  } finally {
    await archive.close()
  }
}

async function cancellations(ctx, completedId, comment) {
  const { page, expect, step, route, state } = ctx
  const { card, t } = evaluation(ctx)
  writeFileSync(path.join(state.WORK, 'pause'), '')
  try {
    const agent = await startAgent(ctx, false)
    expect(agent).not.toBe(completedId)
    await waitForModel(ctx, 'agent')
    await card.getByRole('radio', { name: t.agent.answer, exact: true }).click()
    const response = await responseTo(
      ctx,
      card.getByTestId('answer-estimate'),
      'POST',
      route + '/estimate',
      200,
    )
    await confirm(ctx, 'answer', 'answer-quote', null)
    const answer = await start(ctx, 'answer', {
      request: response.request().postDataJSON(),
      estimate: await response.json(),
    })
    await waitForModel(ctx, 'answer')
    const pending = { agent, answer }
    const first = ctx.locale === 'en' ? 'agent' : 'answer'
    const other = first === 'agent' ? 'answer' : 'agent'
    const select = async (kind) => {
      const name = kind === 'agent' ? t.agent.run : t.agent.answer
      await card.getByRole('radio', { name, exact: true }).click()
    }
    const activeState = { agent: 'running', answer: 'grading' }
    const verifyActive = async (kind) => {
      expect(await byId(ctx, kind, pending[kind])).toMatchObject({
        id: pending[kind],
        kind,
        status: activeState[kind],
        cancellation_requested_at: null,
      })
    }
    await verifyActive(first)
    await verifyActive(other)
    await select(first)
    await cancelWithArchive(ctx, first, pending[first])
    await verifyActive(other)
    await select(other)
    await expect(page.getByTestId('cancel-run-' + pending[other])).toBeEnabled(visible)
    await expect(page.getByTestId('evaluation-history-' + pending[other])).toContainText(
      t.status[activeState[other]],
      visible,
    )
    await step(other + '-still-' + activeState[other])
    await cancelWithArchive(ctx, other, pending[other])
    await select('agent')
    const set = await ctx.api.get(route)
    expect(set).toMatchObject({
      latest_agent_run: { id: agent, status: 'cancelled' },
      latest_run: { id: answer, status: 'cancelled' },
    })
    expect(await byId(ctx, 'agent', completedId)).toMatchObject({
      status: 'completed',
      completed_trials: 4,
    })
    await page.getByTestId('evaluation-history-' + completedId).click()
    await expect(
      card.getByText(`${t.agent.run} · ${t.status.cancelled}`, { exact: true }),
    ).toBeVisible(visible)
    await expect(page.getByTestId('agent-run-detail')).toHaveAttribute(
      'data-run-id',
      completedId,
      visible,
    )
    await page.reload()
    await expect(page.getByTestId('agent-run-detail')).toHaveAttribute(
      'data-run-id',
      completedId,
      visible,
    )
    await expect(page.getByTestId('case-feedback-7')).toContainText(comment, visible)
    await expect(page.getByTestId('studio-context-bar')).toContainText(
      ctx.messages.skill.evaluationSummary.status.cancelled,
      visible,
    )
    await step('restored-history')
    await verifyLanguageChange(ctx, completedId, comment)
    return {
      agent,
      answer,
      cancelledFirst: first,
      remainedActive: other,
      status: activeState[other],
    }
  } finally {
    for (const role of ['agent', 'answer'])
      writeFileSync(path.join(state.WORK, 'release-' + role), '')
  }
}

async function verifyLanguageChange({ page, expect, locale, messages, step }, id, comment) {
  const other = locale === 'ko' ? 'en' : 'ko'
  const path = new URL('../../../../frontend/messages/' + other + '.json', import.meta.url)
  const alternate = JSON.parse(readFileSync(path, 'utf8'))
  async function checkSelection(language, words) {
    await expect(page.locator('html')).toHaveAttribute('lang', language, visible)
    await expect(page.getByTestId('agent-run-detail')).toHaveAttribute('data-run-id', id, visible)
    await expect(page.getByTestId('evaluation-history-' + id)).toHaveAttribute(
      'aria-pressed',
      'true',
      visible,
    )
    await expect(page.getByTestId('case-feedback-7')).toContainText(comment, visible)
    await expect(page.getByTestId('studio-context-bar')).toContainText(
      words.skill.evaluationSummary.status.cancelled,
      visible,
    )
  }
  async function switchLanguage(current, language, next) {
    await button(page, current.sidebar.language.label).click()
    await page
      .getByRole('menuitem', { name: current.sidebar.language[language], exact: true })
      .click()
    await checkSelection(language, next)
    await page.reload()
    await checkSelection(language, next)
  }
  await switchLanguage(messages, other, alternate)
  await step('translated-history')
  await switchLanguage(alternate, locale, messages)
}

async function cancelledInList({ page, expect, step, messages }) {
  await page.goto('/skills', { timeout: 120_000 })
  const row = page.getByRole('row').filter({ hasText: 'sales-report' })
  await expect(row).toContainText(messages.skill.evaluationSummary.status.cancelled, visible)
  await expect(row).not.toContainText(messages.skill.stateFilter.evaluation_failed, visible)
  await expect(row).toContainText(messages.marketplace.badges.origin.created_by_me, visible)
  await step('cancelled-in-list')
}

export default async function skillEvaluation(ctx) {
  const installResult = await install(ctx, 'sales-report')
  const openedRecords = []
  const onRequest = (request) => {
    const pathname = new URL(request.url()).pathname
    if (pathname.startsWith(installResult.route + '/runs/') && pathname.includes('/trials/'))
      openedRecords.push(pathname)
  }
  ctx.page.on('request', onRequest)
  const run = { ...ctx, ...installResult, openedRecords, onRequest }
  const id = await reloadWhileRunning(run)
  const verified = await results(run, id)
  const comment = await feedback(run, id)
  const cancelled = await cancellations(run, id, comment)
  await cancelledInList(ctx)
  return { skillId: run.skillId, setId: run.setId, id, ...verified, cancelled, calls: calls(run) }
}
