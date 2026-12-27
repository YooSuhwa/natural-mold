import {
  bilingualHistory,
  offlineAfterSave,
  oversizedDraft,
  retryRead,
} from './skill-evaluation-recovery.mjs'
import { button, install, responseTo, visible } from './skill-evaluation-shared.mjs'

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
  const input = (number) => page.getByRole('textbox', { name: t.input + ' ' + number, exact: true })
  await oversizedDraft(ctx, draft, id, input(1))
  const revised = locale === 'en' ? 'Monthly sales · orders' : '월별 매출 정리 · 주문 내역'
  const version = await offlineAfterSave(ctx, draft, id, async () => {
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
  })
  expect(version).toMatchObject({ name: submitted, evals })
  await expect(draft.name).toHaveValue(name)
  await retryRead(ctx, draft, version, revised)
  await expect(input(1)).toHaveValue(prompt)
  await expect(input(8)).toHaveValue(extra)
  const saved = await draft.save(version.id)
  expect(saved.name).toBe(revised)
  expect(saved.evals).toHaveLength(evals.length)
  expect(saved.evals[0]).toEqual({ ...evals[0], input: prompt })
  expect(saved.evals.slice(1, 7)).toEqual(evals.slice(1, 7))
  expect(saved.evals[7]).toMatchObject({ input: extra })
  expect(saved.evals[7]).not.toHaveProperty('files')
  await expect(draft.card(saved.id)).toContainText(revised, visible)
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
  return created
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
    await tab.close()
    const historical = await bilingualHistory(run, created)
    return {
      original: installed.setId,
      saved: saved.id,
      updated: updated.id,
      created: created.id,
      historical,
    }
  } finally {
    if (!tab.isClosed()) await tab.close()
  }
}
