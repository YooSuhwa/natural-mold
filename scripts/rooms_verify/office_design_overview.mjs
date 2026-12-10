import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, enterOffice, expect, loginOfficeContext } from './office_live_session.mjs'

const [origin, fixtureFile, output] = process.argv.slice(2)
assert.equal(new URL(origin).hostname, '127.0.0.1')
assert.ok(fixtureFile && output, 'Expected the isolated Room fixture and capture directory')
const fixture = { ...JSON.parse(await readFile(fixtureFile, 'utf8')), app_url: origin }
const wait = { timeout: 30_000 }
await mkdir(output, { recursive: true })
const browser = await chromium.launch({
  channel: 'chromium',
  args: process.platform === 'darwin' ? ['--use-gl=angle', '--use-angle=metal'] : [],
})
const checks = {}
try {
  for (const [kind, size] of [['desktop', { width: 1440, height: 900 }], ['touch', { width: 390, height: 844 }]]) {
    const touch = kind === 'touch'
    const context = await loginOfficeContext(browser, fixture, 'manager', { viewport: size, hasTouch: touch, isMobile: touch })
    const page = await context.newPage()
    const click = target => touch ? target.tap(wait) : target.click(wait)
    const button = name => page.getByRole('button', { name, exact: true })
    const shot = name => page.screenshot({ path: join(output, `${kind}-${name}.png`) })
    await enterOffice(page, fixture.room_id, origin, click)
    const root = page.locator('main[data-office-room-status]')
    const canvas = page.locator('.real-room-canvas canvas')
    const roster = button('명단')
    const menu = button('메뉴')
    await expect(root).toHaveAttribute('data-office-room-status', 'ready', wait)
    await expect(root).toHaveAttribute('data-office-scene', 'on', wait)
    await expect(root.locator('.real-office-header button')).toHaveText(['전체 보기', '명단', '메뉴'])
    await expect(menu).toHaveAttribute('aria-expanded', 'false')
    await expect(roster).toHaveAttribute('aria-expanded', 'false')
    await expect(root.getByRole('region', { name: '직원 명단', exact: true })).toHaveCount(0)
    await expect(root.getByRole('group', { name: '카메라 조작' })).toHaveCount(0)
    const bounds = await canvas.boundingBox()
    assert.deepEqual(bounds, { x: 0, y: 0, ...size })
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), size.width)

    await click(roster)
    const employee = page.locator('[data-office-roster-id]').first()
    await expect(employee).toBeVisible(wait)
    if (touch) await click(employee)
    else { await employee.focus(); await page.keyboard.press('Enter') }
    const panel = page.locator('[data-office-panel="person"]')
    await expect(panel).toBeVisible(wait)
    await expect(roster).toHaveAttribute('aria-expanded', 'false')
    if (touch) await click(panel.getByRole('button', { name: '패널 닫기', exact: true }))
    else await page.keyboard.press('Escape')
    await expect(panel).toHaveCount(0, wait)
    await expect(employee).toBeFocused(wait)
    await click(roster)

    async function light(period) {
      await click(menu)
      const environment = page.getByText('사무실 환경', { exact: true })
      if (!(await button(period).isVisible())) await click(environment)
      await click(button(period))
      await expect(button(period)).toHaveAttribute('aria-pressed', 'true')
      await click(menu)
    }
    async function focusOn(name) {
      await click(menu)
      await click(button(name))
      await click(menu)
    }
    await click(button('전체 보기'))
    await light('점심')
    await shot('noon-overview')
    if (!touch) {
      await focusOn('접수대')
      await shot('noon-reception')
      await focusOn('서버랙 보기')
      await shot('noon-rack')
      await focusOn('온실 보기')
      await shot('noon-greenhouse')
      await light('저녁')
      await shot('evening-greenhouse')
      await focusOn('서버랙 보기')
      await shot('evening-rack')
      await click(button('전체 보기'))
      await shot('evening-overview')
    }
    checks[kind] = { size, bounds, showedDirectoryOnRequest: true, restoredRosterFocus: true, usedProductRoomLink: true }
    await context.close()
  }

  const reduced = await loginOfficeContext(browser, fixture, 'manager', { reducedMotion: 'reduce' })
  const page = await reduced.newPage()
  await enterOffice(page, fixture.room_id, origin)
  await expect(page.locator('[data-office-roster-id]').first()).toBeVisible(wait)
  await expect(page.locator('.real-room-canvas canvas')).toHaveCount(0)
  await page.getByRole('button', { name: '메뉴', exact: true }).click()
  await page.getByRole('link', { name: '3D로 보기', exact: true }).click()
  await expect(page.locator('.real-room-canvas canvas')).toBeVisible(wait)
  checks.reducedMotion = { defaultsToDirectory: true, canOpenReduced3D: true }
  await reduced.close()
} finally {
  await browser.close()
  await writeFile(join(output, 'overview.json'), JSON.stringify(checks, null, 2))
}
