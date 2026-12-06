import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, enterOffice, expect, loginOfficeContext, openOfficeDrawer } from './office_live_session.mjs'

const [origin, fixtureFile, output] = process.argv.slice(2)
if (!origin || !fixtureFile || !output) throw Error('Expected local origin, pending Room fixture and output directory')
assert.equal(new URL(origin).hostname, '127.0.0.1')
const fixture = JSON.parse(await readFile(fixtureFile, 'utf8'))
fixture.app_url = origin
await mkdir(output, { recursive: true })
const browser = await chromium.launch({
  channel: 'chromium',
  args: process.platform === 'darwin' ? ['--use-gl=angle', '--use-angle=metal'] : [],
})
const report = {}
const timeout = { timeout: 40_000 }
try {
  for (const [name, size] of [['desktop', { width: 1440, height: 900 }], ['touch', { width: 390, height: 844 }]]) {
    const mobile = name === 'touch'
    const options = { viewport: size, hasTouch: mobile, isMobile: mobile }
    const context = await loginOfficeContext(browser, fixture, 'manager', {
      viewport: size, hasTouch: mobile, isMobile: mobile,
    })
    let page = await context.newPage()
    let requester
    const metrics = []
    report[name] = metrics
    const activate = (button) => mobile ? button.tap(timeout) : button.click(timeout)
    const capture = async (selector, key, modal = false) => {
      const surface = page.locator(selector)
      await expect(surface).toBeVisible(timeout)
      const rect = await surface.boundingBox()
      assert.ok(rect)
      assert.ok(rect.x >= 0 && rect.x + rect.width <= size.width + 2)
      if (modal) {
        assert.ok(Math.abs(rect.x + rect.width / 2 - size.width / 2) < 3)
        assert.ok(Math.abs(rect.y + rect.height / 2 - size.height / 2) < 4)
        assert.equal(await surface.evaluate((node) => node.matches(':modal')), true)
      } else if (mobile) assert.ok(size.height - rect.y - rect.height <= 18)
      else assert.ok(size.width - rect.x - rect.width <= 28 && rect.x > size.width / 2)
      metrics.push({ key, rect, modal })
      await page.screenshot({ path: join(output, name + '-' + key + '.png') })
    }
    try {
      await enterOffice(page, fixture.room_id, origin, activate)
      await openOfficeDrawer(page, 'roster', activate)
      await expect(page.locator('main[data-office-room-status]')).toHaveAttribute('data-office-room-status', 'ready', timeout)
      const employee = page.locator('[data-office-roster-id="' + fixture.agent_with_appearance + '"]')
      await activate(employee)
      const card = page.locator('[data-office-panel="person"]')
      await expect(card.getByRole('tab', { name: '지금', exact: true })).toHaveAttribute('aria-selected', 'true')
      await capture('[data-office-panel="person"]', 'employee')
      const history = card.getByRole('tab', { name: '일지', exact: true })
      if (mobile) await activate(history)
      else await card.getByRole('tab', { name: '지금', exact: true }).press('ArrowRight')
      await expect(history).toHaveAttribute('aria-selected', 'true')
      const wardrobe = card.locator('[data-office-person-edit]')
      await activate(wardrobe)
      await capture('[data-office-panel="wardrobe"]', 'wardrobe')
      if (mobile) {
        const editor = page.locator('[data-office-panel="wardrobe"]')
        const hand = editor.getByRole('combobox', { name: '손 소품', exact: true })
        await hand.scrollIntoViewIfNeeded(timeout)
        await expect(hand).toBeInViewport()
        await expect(editor.getByRole('button', { name: '저장', exact: true })).toBeInViewport()
      }
      const wardrobeClose = page.locator('[data-office-panel="wardrobe"]').getByRole('button', { name: '닫기', exact: true })
      await activate(wardrobeClose)
      await expect(history).toHaveAttribute('aria-selected', 'true')
      await expect(wardrobe).toBeFocused()
      const request = card.locator('[data-office-person-request]')
      await activate(request)
      await capture('[data-office-panel="request"]', 'request')
      const form = page.locator('[data-office-panel="request"]')
      const target = form.locator('header p')
      await expect(target).toHaveText(await employee.getAttribute('aria-label'))
      assert.ok((await target.boundingBox()).y < (await form.locator('textarea').boundingBox()).y)
      if (mobile) {
        await page.setViewportSize({ width: 390, height: 520 })
        await form.locator('textarea').fill('좁은 작업 영역 입력 확인')
        await expect(form.getByRole('button', { name: '보내기', exact: true })).toBeInViewport()
        await page.setViewportSize(size)
      }
      await activate(page.locator('[data-office-panel="request"]').getByRole('button', { name: '취소', exact: true }))
      await expect(history).toHaveAttribute('aria-selected', 'true')
      await expect(request).toBeFocused()
      await activate(card.getByRole('button', { name: '패널 닫기', exact: true }))
      await openOfficeDrawer(page, 'menu', activate)
      await activate(page.locator('[data-office-reception-request]'))
      await expect(page.locator('[data-office-panel="request"]')).toContainText('담당자는 룸이 정해요')
      await activate(page.locator('[data-office-panel="request"]').getByRole('button', { name: '취소', exact: true }))

      requester = await loginOfficeContext(browser, fixture, 'requester', options)
      page = await requester.newPage()
      await enterOffice(page, fixture.room_id, origin, activate)
      await openOfficeDrawer(page, 'roster', activate)
      await expect(page.locator('main[data-office-room-status]')).toHaveAttribute('data-office-room-status', 'ready', timeout)
      for (const [key, assignmentId] of [
        ['question', fixture.assignment], ['approval', fixture.approval_assignment_id],
      ]) {
        await activate(page.locator('[data-office-roster-id="' + (key === 'question' ? fixture.scripted_recipient_agent_id : fixture.approval_agent_id) + '"]'))
        const row = page.locator('[data-office-panel="person"]').locator('[data-office-assignment-id="' + assignmentId + '"]')
        const opener = row.getByRole('button', { name: '응답하기', exact: true })
        await activate(opener)
        const modal = page.locator('[data-office-decision="' + key + '"]')
        if (key === 'approval')
          await expect(modal.getByRole('button', { name: '승인', exact: true })).toBeVisible(timeout)
        else await expect(modal.locator('.office-paper-actions button').first()).toBeVisible(timeout)
        await capture('[data-office-decision="' + key + '"]', key, true)
        if (mobile) await activate(modal.getByRole('button', { name: '패널 닫기', exact: true }))
        else await page.keyboard.press('Escape')
        await expect(modal).toHaveCount(0)
        await expect(opener).toBeFocused()
        await activate(page.locator('[data-office-panel="person"]').getByRole('button', { name: '패널 닫기', exact: true }))
      }
    } catch (error) {
      await page.screenshot({ path: join(output, name + '-failure.png') }).catch(() => {})
      throw error
    } finally { await requester?.close(); await context.close() }
  }
} finally {
  await writeFile(join(output, 'windows.json'), JSON.stringify(report, null, 2))
  await browser.close()
}
