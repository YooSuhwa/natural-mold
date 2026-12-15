// Each viewport makes a real request, followed by a revision of the same task.
// Run only with an isolated local Room fixture and an available model.
import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, enterOffice, expect, loginOfficeContext, openOfficeDrawer } from './office_live_session.mjs'

const [origin, fixtureFile, output] = process.argv.slice(2)
assert.equal(new URL(origin).hostname, '127.0.0.1')
const fixture = { ...JSON.parse(await readFile(fixtureFile, 'utf8')), app_url: origin }
assert.ok(fixture.room_id && fixture.free_recipient_agent_id)
await mkdir(output, { recursive: true })
const browser = await chromium.launch({
  channel: 'chromium',
  args: process.platform === 'darwin' ? ['--use-gl=angle', '--use-angle=metal'] : ['--use-angle=swiftshader'],
})
const button = (root, name) => root.getByRole('button', { name, exact: true })

async function checkFollowup(width, height, skin) {
  const context = await loginOfficeContext(browser, fixture, 'manager', { viewport: { width, height } })
  const page = await context.newPage()
  const shot = label => page.screenshot({ path: join(output, width + '-' + label + '.png') })
  const history = async () => {
    const response = await context.request.get('/api/rooms/' + fixture.room_id + '/history')
    assert.equal(response.status(), 200)
    return response.json()
  }
  try {
    const prior = new Set((await history()).messages.map(row => row.id))
    await enterOffice(page, fixture.room_id, origin)
    await openOfficeDrawer(page, 'menu')
    await button(page.locator('#office-room-menu'), skin).click()
    await page.locator('[data-office-menu-toggle]').click()
    await openOfficeDrawer(page, 'roster')
    await page.locator('[data-office-roster-id="' + fixture.free_recipient_agent_id + '"]').click()
    const person = page.locator('[data-office-panel="person"]')
    const name = await person.locator('[data-office-panel-title]').innerText()
    await button(person, '대화 열기').click()
    // Regression cases: a cohort number must never affect a unit price or trigger a question.
    const label = width === 1440 ? '모종반 5852726기' : '모종반 5968414기'
    const field = page.getByRole('textbox', { name: '룸 메시지' })
    await field.fill(label + ' 화분 12개를 개당 9,000원에 살 때 총액만 원 단위 숫자로 알려 주세요.')
    await button(page.getByRole('region', { name: '룸 대화' }), '보내기').click()
    await expect(field).toHaveValue('')
    const ready = page.locator('.office-work-notice[data-stage="ready"]').filter({ hasText: label })
    await ready.waitFor({ state: 'attached', timeout: 90_000 })
    const dialog = page.getByRole('dialog', { name: '업무함' })
    const detail = dialog.getByRole('article', { name: '업무 상세' })
    const first = detail.locator('.work-card[data-attempt="1"]')
    const second = detail.locator('.work-card[data-attempt="2"]')
    const open = async () => {
      await page.getByRole('button', { name: /^업무함(?:\s*\d+)?$/ }).first().click({ timeout: 45_000 })
      await dialog.getByRole('searchbox').fill(label)
      await dialog.locator('.work-list button').filter({ hasText: label }).first().click()
      await expect(detail.locator('.work-request')).toContainText(label)
      await expect(first.locator('.work-answer')).toContainText(/108,?000/)
    }
    await open()
    await expect(detail.locator('.work-repeat')).toContainText('새 업무로 접수')
    const revise = button(first, name + '의 1회차 결과에 수정 요청')
    await revise.click()
    const text = first.getByRole('textbox', { name: name + '에게 전달할 내용' })
    await expect(text).toBeFocused()
    const send = button(first, '수정 요청 보내기')
    await text.fill('  ')
    await expect(send).toBeDisabled()
    await text.fill('🌱'.repeat(16_001))
    await expect(send).toBeDisabled()
    await expect(first.getByRole('alert')).toContainText('16,000')
    await text.fill('🌱'.repeat(16_000))
    await expect(send).toBeEnabled()
    await button(first, '취소').click()
    await expect(revise).toBeFocused()
    await revise.click()
    await expect(text).toHaveValue('')
    await text.fill('수량은 그대로 두고 화분 한 개의 가격만 10,000원으로 바꿔 다시 계산해 주세요. 총액만 숫자로 적어 주세요.')
    const draft = await text.inputValue()
    // A filtered-out detail must not accept actions. Clearing the filter must
    // restore the same draft, even if the search paged through older requests.
    const search = dialog.getByRole('searchbox')
    const paginated = await button(dialog, '이전 업무에서 더 찾기').isVisible()
    if (paginated) {
      const pending = page.waitForRequest(request => {
        const url = new URL(request.url())
        return url.pathname.endsWith('/history') && url.searchParams.has('before')
      })
      await search.fill('잠시 멈출 검색 ' + crypto.randomUUID())
      await pending
      await button(dialog, '검색 멈추기').click()
      await expect(dialog.getByRole('status')).toContainText('여기까지는')
      await expect(button(dialog, '이전 업무에서 더 찾기')).toBeEnabled()
      await shot('paused')
    }
    let pages = 0
    page.on('response', response => {
      const url = new URL(response.url())
      if (response.ok() && url.pathname.endsWith('/history') && url.searchParams.has('before')) pages++
    })
    await search.fill('해당 없음 ' + crypto.randomUUID())
    await expect(detail).toBeHidden()
    await expect(dialog.getByRole('status')).toHaveText(/일치하는 요청이 없어요/, { timeout: 30_000 })
    if (paginated) assert.ok(pages > 0 && pages <= 5)
    await shot('filtered')
    await search.fill('')
    await expect(text).toHaveValue(draft)
    await text.focus()
    await send.scrollIntoViewIfNeeded()
    await text.evaluate(node => node.setSelectionRange(4, 9))
    // Exercise the actual identity/permission refetch triggered on window activation.
    const checked = page.waitForResponse(r => new URL(r.url()).pathname === '/api/me/settings' && r.ok())
    await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await checked
    await expect(text).toBeFocused()
    await expect(text).toHaveValue(draft)
    assert.deepEqual(await text.evaluate(node => [node.selectionStart, node.selectionEnd]), [4, 9])
    await text.press('End')
    await shot('compose')
    await send.click()
    await expect(detail.getByRole('status').filter({ hasText: '수정 요청을 접수했어요' })).toBeVisible()
    await shot('accepted')
    const verify = async () => {
      await expect(first.locator('.work-answer')).toContainText(/108,?000/)
      await expect(second.locator('.work-answer')).toContainText(/120,?000/, { timeout: 90_000 })
      await expect(first.locator('.work-followup')).toHaveCount(0)
      await expect(button(second, name + '의 2회차 결과에 수정 요청')).toBeEnabled()
      await expect(detail.locator('.work-card').first()).toHaveAttribute('data-attempt', '2')
      assert.ok(await detail.evaluate(node => node.scrollWidth <= node.clientWidth))
    }
    await verify()
    await shot('both')
    await page.reload()
    await open()
    await verify()
    await shot('reopened')

    const { messages, assignments, items } = await history()
    const requests = messages.filter(message => !prior.has(message.id) && message.body?.includes(label))
    assert.equal(requests.length, 1)
    const attempts = assignments.filter(row => row.messageId === requests[0].id)
      .sort((a, b) => a.attemptNo - b.attemptNo)
    assert.deepEqual(attempts.map(row => row.attemptNo), [1, 2])
    assert.equal(attempts[0].taskId, attempts[1].taskId)
    assert.equal(attempts[0].requestId, attempts[1].requestId)
    assert.notEqual(attempts[0].id, attempts[1].id)
    for (const [index, row] of attempts.entries()) {
      assert.equal(row.status, 'completed')
      assert.equal(row.assignee.id, fixture.free_recipient_agent_id)
      assert.equal(row.canFollowup, index === 1)
      const results = items.filter(item => item.kind === 'result' && item.assignmentId === row.id)
      assert.equal(results.length, 1)
      assert.match(results[0].body, index ? /120,?000/ : /108,?000/)
    }
    return { width, height, skin, requests: requests.length, attempts: attempts.length, pages, reloaded: true }
  } catch (error) {
    await shot('failure').catch(() => {})
    throw error
  } finally {
    await context.close()
  }
}

try {
  const results = [await checkFollowup(1440, 900, '크리스마스'), await checkFollowup(390, 844, '할로윈')]
  await writeFile(join(output, 'result.json'), JSON.stringify(results, null, 2))
} finally {
  await browser.close()
}
