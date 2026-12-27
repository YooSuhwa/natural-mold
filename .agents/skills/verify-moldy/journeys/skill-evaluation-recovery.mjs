import { readFileSync } from 'node:fs'
import { historicalFailures, holdReadOrWrite } from './skill-evaluation-db.mjs'
import { button, responseTo, visible } from './skill-evaluation-shared.mjs'

export async function oversizedDraft(ctx, draft, id, input) {
  const { t, step, expect, page, evals } = ctx
  const original = evals[0].input
  const long = original.repeat(Math.ceil(16_385 / Buffer.byteLength(original)))
  await input.fill(long)
  const rejected = await draft.save(id, 422)
  expect(rejected.error).toMatchObject({ code: 'VALIDATION_ERROR' })
  const message = page.getByRole('alert').filter({ hasText: t.caseEditor.caseTooLarge })
  await expect(message).toHaveText(t.caseEditor.caseTooLarge, visible)
  await expect(input).toBeEditable()
  await expect(draft.saveButton).toBeEnabled()
  await expect(input).toHaveValue(long)
  await expect(message).toBeFocused(visible)
  await expect(message).toBeInViewport(visible)
  await step(
    'invalid-size-preserved',
    'Expected validation error (422). The draft remains editable.',
  )
  await input.fill(original)
  await expect(message).toBeHidden(visible)
  await expect(draft.saveButton).toBeEnabled()
}

export async function offlineAfterSave(ctx, draft, id, edit) {
  const { page, context, expect, sets, t, step } = ctx
  const cdp = await context.newCDPSession(page)
  const lock = await holdReadOrWrite(ctx, id, 'save')
  async function interrupt() {
    try {
      await lock.waitForClient()
      await edit()
      await cdp.send('Network.enable')
      await cdp.send('Network.emulateNetworkConditionsByRule', {
        offline: true,
        matchedNetworkConditions: [
          { urlPattern: '', latency: 0, downloadThroughput: -1, uploadThroughput: -1 },
        ],
      })
    } finally {
      await lock.release()
    }
  }
  try {
    const [version, failed] = await Promise.all([
      draft.save(id),
      page.waitForEvent('requestfailed', {
        predicate: (r) => r.method() === 'GET' && new URL(r.url()).pathname === sets,
        timeout: 120_000,
      }),
      interrupt(),
    ])
    expect(failed.failure()?.errorText).toBe('net::ERR_INTERNET_DISCONNECTED')
    const saved = page.getByRole('alert').filter({ hasText: t.caseEditor.savedRefreshFailed })
    await expect(saved).toBeVisible(visible)
    await expect(draft.saveButton).toBeDisabled()
    await saved.scrollIntoViewIfNeeded()
    await step(
      'saved-refresh-failed',
      'The save succeeded (201). Chromium went offline for the next request.',
    )
    return version
  } finally {
    await cdp.send('Network.emulateNetworkConditionsByRule', {
      offline: false,
      matchedNetworkConditions: [],
    })
    await cdp.detach()
  }
}

export async function retryRead(ctx, draft, version, name) {
  const { page, expect, step, sets, t } = ctx
  const retry = button(page, t.caseEditor.retry)
  const writes = []
  const watch = (r) => {
    if (new URL(r.url()).pathname.startsWith(sets) && r.method() !== 'GET') writes.push(r.method())
  }
  const lock = await holdReadOrWrite(ctx, version.id, 'reload')
  async function editDuringRead() {
    try {
      await lock.waitForClient()
      await expect(page.getByText(t.caseEditor.loading, { exact: true })).toBeVisible(visible)
      await draft.name.fill(name)
      await expect(draft.saveButton).toBeDisabled()
      await step('typing-during-retry')
    } finally {
      await lock.release()
    }
  }
  page.on('request', watch)
  try {
    const [list] = await Promise.all([responseTo(ctx, retry, 'GET', sets, 200), editDuringRead()])
    expect(await list.json()).toContainEqual(
      expect.objectContaining({ id: version.id, name: version.name }),
    )
    await expect(page.getByText(t.caseEditor.changedDuringSave, { exact: true })).toBeVisible(
      visible,
    )
    await expect(draft.name).toHaveValue(name)
    expect(writes).toEqual([])
    await step('late-list-preserved')
  } finally {
    page.off('request', watch)
  }
}

export async function bilingualHistory(ctx, set) {
  const { page, expect, step, api, sets, messages, locale } = ctx
  const rows = await historicalFailures(ctx, set.id)
  await page.setViewportSize({ width: 1440, height: 1500 })
  const other = locale === 'ko' ? 'en' : 'ko'
  const path = new URL('../../../../frontend/messages/' + other + '.json', import.meta.url)
  const next = JSON.parse(readFileSync(path, 'utf8'))
  const existing = await api.get(sets + '/' + set.id + '/runs?kind=answer')
  async function verify(language, words) {
    await page.reload()
    await expect(page.locator('html')).toHaveAttribute('lang', language, visible)
    const card = page.getByTestId('evaluation-set-' + set.id)
    await expect(card).toContainText(set.name, visible)
    const t = words.skill.detailDialog.evaluation
    await card.getByRole('radio', { name: t.agent.answer, exact: true }).click()
    const detail = page
      .locator('section')
      .filter({
        has: page.getByRole('heading', { name: t.detailTitle, exact: true }),
      })
      .last()
    for (const [code, key] of [
      ['run_timeout', 'timeout'],
      ['legacy_sales_error_01', 'unknown'],
    ]) {
      const id = rows[code]
      expect(existing).toContainEqual(
        expect.objectContaining({ id, error_message: code, status: 'failed' }),
      )
      const history = page.getByTestId('evaluation-history-' + id)
      const localized = t.agent.failures[key]
      await expect(history).toContainText(localized, visible)
      await history.click()
      await expect(detail).toContainText(id, visible)
      await expect(detail).toContainText(localized, visible)
      await expect(page.locator('body')).not.toContainText(code)
      await detail.evaluate((element) => element.scrollIntoView({ block: 'start' }))
      await expect(detail.getByText(id, { exact: true })).toBeInViewport(visible)
      await expect(detail.getByText(localized, { exact: true })).toBeInViewport(visible)
      await expect(history.getByText(localized, { exact: true })).toBeInViewport(visible)
      await step(
        language + '-' + key,
        'Historical fixture. The same saved run is read via the API in each language.',
      )
    }
    expect(await api.get(sets + '/' + set.id + '/runs?kind=answer')).toEqual(existing)
    await button(card, words.skill.intake.edit).click()
    const input = page.getByRole('textbox', { name: words.skill.intake.input + ' 1', exact: true })
    await expect(input).toHaveValue(set.evals[0].input, visible)
    await input.scrollIntoViewIfNeeded()
    await step(language + '-saved-values')
    await button(page, words.skill.intake.caseEditor.close).click()
  }
  await verify(locale, messages)
  await button(page, messages.sidebar.language.label).click()
  await page.getByRole('menuitem', { name: messages.sidebar.language[other], exact: true }).click()
  await expect(page.locator('html')).toHaveAttribute('lang', other, visible)
  await verify(other, next)
  return rows
}
