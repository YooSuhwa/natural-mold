import { spawn } from 'node:child_process'
import { once } from 'node:events'
import path from 'node:path'
import { button, install, responseTo, visible } from './skill-evaluation-shared.mjs'

async function holdVersion({ state, expect }, id) {
  expect(state.PG_DB).toBe('moldy_skill_evaluation')
  const child = spawn(
    path.join(state.PG_BIN, 'psql'),
    [
      '-XqAtw',
      '-v',
      'ON_ERROR_STOP=1',
      '-h',
      '127.0.0.1',
      '-p',
      state.PG_PORT,
      '-U',
      'moldy',
      '-d',
      state.PG_DB,
      '-v',
      'target=' + id,
      '-v',
      'directory=' + state.PG_DATA,
    ],
    { env: { PGPASSFILE: path.join(state.WORK, 'pgpass') }, stdio: ['pipe', 'pipe', 'inherit'] },
  )
  const closed = once(child, 'close')
  const locked = once(child.stdout, 'data', { signal: AbortSignal.timeout(30_000) })
  child.stdin.write(`BEGIN;
    SET LOCAL idle_in_transaction_session_timeout = '120s';
    SELECT id FROM skill_evaluation_sets
    WHERE current_setting('data_directory') = :'directory' AND id = :'target'::uuid
    FOR UPDATE;
  `)
  const release = async () => {
    child.stdin.end('ROLLBACK;\n')
    expect((await closed)[0]).toBe(0)
  }
  try {
    const [line] = await Promise.race([locked, closed])
    expect(String(line).trim()).toBe(id)
    return release
  } catch (error) {
    child.stdin.end()
    throw error
  }
}

function editor(ctx, page) {
  const { expect, t, sets } = ctx
  const name = page.getByRole('textbox', { name: t.name, exact: true })
  const saveButton = button(page, t.save)
  const card = (id) => page.getByTestId('evaluation-set-' + id)
  const open = async (id) => {
    await button(card(id), t.edit).click()
    await expect(name).toBeVisible(visible)
  }
  const save = async (id, status = 201) => {
    const response = await responseTo({ page, expect }, saveButton, 'PUT', sets + '/' + id, status)
    expect(response.request().headers()['if-match']).toBe('"' + id + '"')
    return response.json()
  }
  return { page, open, save, name, saveButton, card }
}

async function saveWhileEditing(ctx, draft, id) {
  const { expect, step, t, page, locale, evals } = ctx
  const submitted = locale === 'en' ? 'Monthly sales · receipts' : '월별 매출 정리 · 영수증'
  const name = locale === 'en' ? 'Monthly sales · invoices' : '월별 매출 정리 · 거래 명세'
  const prompt = locale === 'en' ? 'Summarize the January sales.' : '1월 매출 합계를 알려 주세요.'
  const extra = locale === 'en' ? 'Summarize sales by store.' : '매장별 매출 합계를 알려 주세요.'
  await draft.open(id)
  await draft.name.fill(submitted)
  const release = await holdVersion(ctx, id)
  const input = (number) => page.getByRole('textbox', { name: t.input + ' ' + number, exact: true })
  async function typeWhilePending() {
    try {
      await expect(page.getByText(t.caseEditor.saving, { exact: true })).toBeVisible(visible)
      await expect(draft.saveButton).toBeDisabled()
      await expect(button(page, t.hide)).toBeDisabled()
      await draft.name.fill(name)
      await input(1).fill(prompt)
      await button(page.getByRole('group', { name: t.input + ' 8', exact: true }), t.remove).click()
      await button(page, t.addCase).click()
      await input(8).fill(extra)
      await draft.name.scrollIntoViewIfNeeded()
      await step('typing-while-saving')
    } finally {
      await release()
    }
  }
  const [version] = await Promise.all([draft.save(id), typeWhilePending()])
  expect(version).toMatchObject({ name: submitted, evals })
  await expect(page.getByText(t.caseEditor.changedDuringSave, { exact: true })).toBeVisible(visible)
  await expect(draft.name).toHaveValue(name)
  await expect(input(1)).toHaveValue(prompt)
  await expect(input(8)).toHaveValue(extra)
  const saved = await draft.save(version.id)
  expect(saved.name).toBe(name)
  expect(saved.evals).toHaveLength(evals.length)
  expect(saved.evals[0]).toEqual({ ...evals[0], input: prompt })
  expect(saved.evals.slice(1, 7)).toEqual(evals.slice(1, 7))
  expect(saved.evals[7]).toMatchObject({ input: extra })
  expect(saved.evals[7]).not.toHaveProperty('files')
  await expect(draft.card(saved.id)).toContainText(name, visible)
  return saved
}

async function stale(ctx, draft, base, next, name) {
  const { expect, step, page, t } = ctx
  const conflict = await draft.save(base.id, 412)
  expect(conflict.error).toMatchObject({ code: 'stale_version', details: { latest: next } })
  await expect(draft.name).toHaveValue(name)
  await expect(draft.saveButton).toBeDisabled(visible)
  const load = button(page, t.reloadSets)
  await load.scrollIntoViewIfNeeded()
  await step(next ? 'version-conflict' : 'hidden-conflict')
  await load.click()
  await expect(draft.name).toHaveValue(name)
}

async function compare(ctx, draft, other, base) {
  const { t, expect, step, page, locale } = ctx
  const name = locale === 'en' ? 'Monthly sales · confirmed' : '월별 매출 정리 · 확정'
  const competing = locale === 'en' ? 'Monthly sales · review' : '월별 매출 정리 · 검토'
  await draft.open(base.id)
  await draft.name.fill(name)
  await step('local-draft')
  await other.open(base.id)
  await other.name.fill(competing)
  const version = await other.save(base.id)
  await expect(other.card(version.id)).toContainText(competing, visible)
  await stale(ctx, draft, base, version.id, name)
  const latest = page.getByRole('region', { name: t.caseEditor.latest })
  await expect(latest).toContainText(competing, visible)
  await expect(draft.name).toHaveValue(name)
  await expect(draft.saveButton).toBeDisabled()
  await step('compare-latest')
  await button(latest, t.caseEditor.confirmLatest).click()
  await expect(draft.name).toHaveValue(name)
  const updated = await draft.save(version.id)
  expect(updated).toMatchObject({ name, evals: base.evals })
  await expect(draft.card(updated.id)).toContainText(name, visible)
  await step('saved-new-version')
  return updated
}

async function hidden(ctx, draft, other, base) {
  const { page, t, locale, sets, expect, step, api } = ctx
  const name = locale === 'en' ? 'Monthly sales · revised' : '월별 매출 정리 · 수정'
  await draft.open(base.id)
  await draft.name.fill(name)
  await other.page.reload()
  await other.open(base.id)
  await button(other.page, t.hide).click()
  const hide = button(other.page.getByRole('alertdialog'), t.hide)
  const response = await responseTo(
    { page: other.page, expect },
    hide,
    'DELETE',
    sets + '/' + base.id,
    204,
  )
  expect(response.request().headers()['if-match']).toBe('"' + base.id + '"')
  await stale(ctx, draft, base, null, name)
  await expect(page.getByText(t.caseEditor.hidden)).toBeVisible(visible)
  expect(await api.get(sets)).toEqual([])
  const create = button(page, t.caseEditor.createFromDraft)
  await create.scrollIntoViewIfNeeded()
  await step('preserved-draft')
  const post = await responseTo(ctx, create, 'POST', sets, 201)
  expect(post.request().headers()).not.toHaveProperty('if-match')
  const created = await post.json()
  expect(created.id).not.toBe(base.id)
  await page.reload()
  await expect(draft.card(created.id)).toContainText(name, visible)
  expect(await api.get(sets + '/' + created.id)).toMatchObject({ name, evals: base.evals })
  await step('saved-from-draft')
  return created.id
}

export default async function editEvaluation(ctx) {
  const installed = await install(ctx, 'sales-review')
  const sets = '/api/skills/' + installed.skillId + '/evaluations'
  const run = { ...ctx, ...installed, sets, t: ctx.messages.skill.intake }
  const draft = editor(run, ctx.page)
  const saved = await saveWhileEditing(run, draft, installed.setId)
  const tab = await ctx.context.newPage()
  try {
    tab.setDefaultTimeout(90_000)
    await tab.goto(ctx.page.url())
    const other = editor(run, tab)
    const updated = await compare(run, draft, other, saved)
    const created = await hidden(run, draft, other, updated)
    return { original: installed.setId, saved: saved.id, updated: updated.id, created }
  } finally {
    await tab.close()
  }
}
