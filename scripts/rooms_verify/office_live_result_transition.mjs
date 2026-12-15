// Run only with an isolated local Room fixture. Each viewport submits one
// real request unless --journal or --history is used to revisit a completed job.
import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, enterOffice, expect, loginOfficeContext, openOfficeDrawer } from './office_live_session.mjs'

const [origin, fixtureFile, output, scenario] = process.argv.slice(2)
assert.equal(new URL(origin).hostname, '127.0.0.1')
const fixture = { ...JSON.parse(await readFile(fixtureFile, 'utf8')), app_url: origin }
assert.ok(fixture.room_id && fixture.free_recipient_agent_id)
await mkdir(output, { recursive: true })
const browser = await chromium.launch({
  channel: 'chromium',
  args: process.platform === 'darwin' ? ['--use-gl=angle', '--use-angle=metal'] : ['--use-angle=swiftshader'],
})
const button = (root, name) => root.getByRole('button', { name, exact: true })

// Optional second pass on a named throwaway Room. Re-save its existing name
// to request an actual snapshot refresh while the detail button is held.
async function prepareRefresh(context) {
  const path = '/api/rooms/' + fixture.room_id
  const current = await context.request.get(path)
  assert.equal(current.status(), 200)
  const room = await current.json()
  assert.ok(room.name && room.permissions.includes('can_edit_room'))
  const csrf = (await context.cookies()).find(cookie => cookie.name === 'moldy_csrf')
  return async () => {
    const operation = 'room_metadata'
    const clientRequestId = randomUUID()
    const command = { operation, clientRequestId, expectedVersion: room.metadata_version, field: 'name', text: room.name }
    const response = await context.request.post(path + '/commands', {
      headers: { 'X-CSRF-Token': csrf.value, Accept: 'text/event-stream' },
      data: {
        threadId: room.id, runId: 'mctl1:' + operation + ':' + clientRequestId, protocolVersion: '1.0',
        messages: [], tools: [], context: [], state: {}, forwardedProps: { moldy: command },
      },
    })
    assert.equal(response.status(), 200)
    assert.match(await response.text(), /moldy\.command_receipt/)
  }
}

// Use a unique query for a completed job beyond the first authorized page.
// Do not write a new message or approve a result in this scenario.
async function checkHistory(page, context, shot, pause) {
  const query = fixture.history_query?.trim()
  assert.ok(query, 'Set history_query on the isolated Room fixture')
  await page.getByRole('button', { name: /^업무함(?:\s*\d+)?$/ }).first().click({ timeout: 45_000 })
  const inbox = page.getByRole('dialog', { name: '업무함' })
  const search = inbox.getByRole('searchbox')
  const hits = inbox.locator('.work-list button[data-stage]')
  const article = inbox.getByRole('article', { name: '업무 상세' })
  const request = article.locator('.work-request p')
  const answers = article.locator('.work-answer')
  const actions = article.getByRole('button', { name: /수정 요청|룸에 공개하기/ })
  await expect(button(inbox, '이전 업무 더 보기')).toBeVisible()
  await expect(hits.filter({ hasText: query })).toHaveCount(0)
  await search.fill(query)
  await expect(hits).toHaveCount(1, { timeout: 60_000 })
  await hits.click()
  await expect(request).toContainText(query)
  await expect(answers.first()).toBeVisible()
  const body = await request.innerText()
  const original = await answers.allInnerTexts()
  const controls = await actions.allInnerTexts()
  assert.ok(original.length && controls.length)
  await shot('before')
  const refresh = await prepareRefresh(context)
  await refresh()
  await expect(inbox.getByRole('status')).toContainText('업무를 확인하고 있어요.')
  await expect(inbox.locator('.work-card, .work-list, input, textarea')).toHaveCount(0)
  await expect(inbox).not.toContainText(query)
  const since = Date.now()
  await shot('checking')
  const match = async () => {
    await expect(search).toHaveValue(query, { timeout: 45_000 })
    await expect(hits).toHaveCount(1)
    await expect(hits).toHaveAttribute('aria-current', 'true')
    await expect(request).toHaveText(body)
    await expect.poll(() => answers.allInnerTexts()).toEqual(original)
  }
  const status = article.locator('.work-preview-status')
  await expect(status).toContainText('읽기와 복사만', { timeout: 45_000 })
  await match()
  await expect(actions).toHaveCount(0)
  const previewMs = Date.now() - since
  await shot('preview')
  if (pause) {
    await button(inbox, '검색 멈추기').click()
    await expect(status).toContainText('미리보기')
    await match()
    await expect(actions).toHaveCount(0)
    await shot('paused')
    await button(inbox, '이전 업무에서 더 찾기').click()
  }
  await expect(status).toHaveCount(0, { timeout: 60_000 })
  await match()
  await expect.poll(() => actions.allInnerTexts()).toEqual(controls)
  const restoredMs = Date.now() - since
  await shot('restored')
  await button(inbox, '업무함 닫기').click()
  await page.getByRole('button', { name: /^업무함(?:\s*\d+)?$/ }).first().click()
  await expect(search).toHaveValue('')
  return { previewMs, restoredMs, pause, restored: true, sameAnswers: true, sameControls: true }
}

async function checkPress(width, height, skin) {
  const context = await loginOfficeContext(browser, fixture, 'manager', { viewport: { width, height } })
  try {
    const refresh = scenario === '--refresh' || scenario === '--journal' ? await prepareRefresh(context) : null
    const page = await context.newPage()
    const shot = label => page.screenshot({ path: join(output, width + '-' + label + '.png') })
    await enterOffice(page, fixture.room_id, origin)
    await openOfficeDrawer(page, 'menu')
    await button(page.locator('#office-room-menu'), skin).click()
    await page.locator('[data-office-menu-toggle]').click()
    if (scenario === '--history') {
      return { width, height, skin, ...await checkHistory(page, context, shot, width < 700) }
    }
    const person = page.locator('[data-office-panel="person"]')
    const select = async () => {
      await openOfficeDrawer(page, 'roster')
      await page.locator('[data-office-roster-id="' + fixture.free_recipient_agent_id + '"]').click()
      await expect(person).toBeVisible()
    }
    await select()
    const name = await person.locator('[data-office-panel-title]').innerText()
    if (scenario === '--journal') {
      // Require at least two jobs. The failure was silent because the latest
      // one was still valid when the previously selected result disappeared.
      await person.getByRole('tab', { name: '일지', exact: true }).click()
      const picker = person.getByRole('combobox', { name: '업무 고르기' })
      const log = person.locator('ol.office-record-list').first()
      await expect(picker).toBeVisible({ timeout: 35_000 })
      const options = await picker.locator('option').evaluateAll(rows => rows.map(row => row.value))
      const prior = fixture.journal_assignment_id ?? options[1]
      assert.ok(prior && options.includes(prior) && prior !== options[0])
      await picker.selectOption(prior)
      await expect(log).toBeVisible({ timeout: 35_000 })
      const attempt = await picker.evaluate(el => el.selectedOptions[0].text)
      const moments = await log.innerText()
      await shot('selected')
      await refresh()
      await expect(person).toHaveAttribute('aria-busy', 'true')
      assert.ok(!(await person.textContent()).includes(name))
      await expect(person.locator('select, .office-record-work, .office-record-list')).toHaveCount(0)
      await shot('checking')
      await expect(picker).toHaveValue(prior, { timeout: 35_000 })
      assert.equal(await picker.evaluate(el => el.selectedOptions[0].text), attempt)
      await expect.poll(() => log.innerText(), { timeout: 35_000 }).toBe(moments)
      await shot('resumed')
      await button(person, '진행 내용과 결과 보기').click()
      const card = page.getByRole('article', { name: '업무 상세' }).locator('.work-card').first()
      await expect(card.getByRole('heading', { name, exact: true })).toBeVisible()
      await expect(card.locator('.work-answer').first()).toBeVisible()
      assert.ok(attempt.includes('배정 ' + await card.getAttribute('data-attempt') + '회차'))
      await shot('opened')
      const inbox = page.getByRole('dialog', { name: '업무함' })
      const search = inbox.getByRole('searchbox')
      const body = await inbox.locator('.work-request p').innerText()
      const query = Array.from(body).slice(0, 9).join('').trim()
      const answer = await card.locator('.work-answer').first().innerText()
      assert.ok(query && answer)
      await search.fill(query)
      await expect(search).toBeFocused()
      const results = inbox.locator('.work-list button[data-stage]')
      const visible = await results.allInnerTexts()
      assert.ok(visible.length)
      await shot('filtered')
      const reread = await prepareRefresh(context)
      await reread()
      await expect(inbox.getByRole('status')).toContainText('업무를 확인하고 있어요.')
      await expect(inbox.locator('.work-card, .work-list, input, textarea')).toHaveCount(0)
      assert.ok(!(await inbox.textContent()).includes(query))
      await shot('revalidating')
      await expect(search).toHaveValue(query, { timeout: 35_000 })
      await expect(search).toBeFocused()
      await expect.poll(() => results.allInnerTexts()).toEqual(visible)
      await expect(inbox.locator('.work-request p')).toHaveText(body)
      await expect.poll(() => card.locator('.work-answer').first().innerText()).toBe(answer)
      await shot('filtered-again')
      return { width, height, skin, choices: options.length, restored: true, resultOpened: true, searchRestored: true }
    }
    await button(person, '대화 열기').click()
    const title = '주말 허브 교실 ' + width + '기 ' + String(Date.now()).slice(-5)
    const field = page.getByRole('textbox', { name: '룸 메시지' })
    await field.fill(title + ' 참가자 모집 글을 제목과 세 문장으로 써 주세요. 모종 심기 수업이고 정원은 12명, 참가비는 2만 5천 원입니다. 날짜와 장소는 미정이니 생략하세요.')
    await button(page.getByRole('region', { name: '룸 대화' }), '보내기').click()
    await expect(field).toHaveValue('')
    await select()
    const active = person.locator('[data-office-assignment-id]').filter({ hasText: title })
    await expect(active).toBeVisible({ timeout: 20_000 })
    const open = button(person, '진행 내용과 결과 보기')
    const handle = await open.elementHandle()
    const before = await handle.boundingBox()
    assert.ok(before)
    // Press just inside the top edge so even one extra line in the header
    // would lose the click. Wait for a real result with the pointer held.
    await page.mouse.move(before.x + before.width / 2, before.y + 5)
    await page.mouse.down()
    let after
    try {
      await shot('running')
      if (refresh) {
        await refresh()
        await expect(person).toHaveAttribute('aria-busy', 'true')
        assert.ok(await handle.evaluate(node => node.isConnected && node.disabled && node.hidden && !node.textContent))
        assert.ok(!(await person.textContent()).includes(title))
        assert.ok(!(await person.textContent()).includes(name))
        await expect(person.locator('[data-office-assignment-id],a')).toHaveCount(0)
        const notice = page.locator('[data-refreshing-scene]')
        await expect(notice).toBeVisible()
        const [banner, card] = await Promise.all([notice.boundingBox(), person.boundingBox()])
        assert.ok(banner && card)
        assert.ok(banner.x + banner.width <= card.x || banner.y + banner.height <= card.y)
        await shot('sync')
        await expect(person).toContainText(title, { timeout: 35_000 })
        await expect(page.locator('.office-work-notice')).toContainText(title)
        assert.ok(await open.evaluate((node, pressed) => node === pressed, handle))
      }
      const ready = page.locator('.office-work-notice[data-stage="ready"]').filter({ hasText: title })
      await ready.waitFor({ state: 'attached', timeout: 90_000 })
      await expect(active).toHaveCount(0)
      await expect(person).toContainText(title)
      await shot('completed')
      assert.ok(await open.evaluate((node, pressed) => node === pressed, handle))
      after = await handle.boundingBox()
      assert.ok(after && Math.abs(after.y - before.y) < 0.5 && Math.abs(after.x - before.x) < 0.5)
    } finally {
      await page.mouse.up()
    }
    const detail = page.getByRole('article', { name: '업무 상세' })
    await expect(detail.locator('.work-request')).toContainText(title)
    await expect(detail).toContainText(name)
    await expect(detail.locator('.work-result').first()).toBeVisible()
    await shot('detail')
    // Optional with an existing history: the employee opened the latest
    // assignment, but the user then selected an older, different request.
    const checkInbox = process.argv.includes('--inbox')
    if (checkInbox) {
      const refreshInbox = await prepareRefresh(context)
      const inbox = page.getByRole('dialog', { name: '업무함' })
      const shell = await inbox.elementHandle()
      const previous = inbox.locator('.work-list button[data-stage="ready"]:not([aria-current])').first()
      await previous.click()
      const request = detail.locator('.work-request p')
      await expect(request).not.toContainText(title)
      const body = await request.innerText()
      const results = detail.locator('.work-result')
      await expect(results.first()).toBeVisible()
      const answers = await results.allInnerTexts()
      assert.ok(body && !body.includes(title) && answers.length)
      await shot('history')
      await refreshInbox()
      await expect(inbox.getByRole('status')).toContainText('업무를 확인하고 있어요.')
      assert.ok(await shell.evaluate(node => node.isConnected && node.matches(':modal')))
      assert.ok(!(await inbox.textContent()).includes(body))
      assert.equal(await inbox.locator('.work-card, .work-list, input, textarea').count(), 0)
      await shot('checking')
      await expect(request).toHaveText(body, { timeout: 35_000 })
      await expect.poll(() => results.allInnerTexts()).toEqual(answers)
      assert.ok(await inbox.evaluate((node, original) => node === original, shell))
      await expect.poll(() => inbox.locator('.work-list button[aria-current]').evaluate(node => {
        const card = node.getBoundingClientRect()
        const list = node.parentElement.getBoundingClientRect()
        return card.left >= list.left - 1 && card.right <= list.right + 1 &&
          card.top >= list.top - 1 && card.bottom <= list.bottom + 1
      })).toBe(true)
      await shot('restored')
    }
    return { width, height, skin, before, after, resultOpened: true, checkedRefresh: !!refresh, checkInbox }
  } finally {
    await context.close()
  }
}

try {
  const results = [await checkPress(1440, 900, '크리스마스'), await checkPress(390, 844, '할로윈')]
  await writeFile(join(output, 'result.json'), JSON.stringify(results, null, 2))
} finally {
  await browser.close()
}
