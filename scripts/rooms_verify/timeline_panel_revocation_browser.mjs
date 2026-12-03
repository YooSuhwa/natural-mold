import assert from 'node:assert/strict'
import { readFileSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { browserSession, openRoom, roomPath, roomRow } from './timeline_browser_session.mjs'

const { chromium, expect } = createRequire(new URL('../../frontend/package.json', import.meta.url))('@playwright/test')
const state = JSON.parse(readFileSync(process.argv[2]))
const [grant, message, assignment, sibling, siblingMessage] = state.ids
const browser = await chromium.launch()
try {
  const viewport = { width: 1280, height: 900 }
  const user = await browserSession(browser, state, state.requester, state.api_url, viewport)
  const owner = await browserSession(browser, state, state.manager, state.second_api_url, viewport)
  const layout = []
  for (const width of [1280, 820, 390]) {
    const page = user.page
    await page.setViewportSize({width,height:900})
    await page.goto('/projects')
    const link = page.locator('main a[data-room-link][href="' + roomPath(state.room) + '"]').last()
    await link.focus()
    await page.keyboard.press('Enter')
    await expect(page).toHaveURL(url => url.pathname === roomPath(state.room))
    const open = roomRow(page,message).locator('[data-room-action="thread"]')
    await open.focus()
    await page.keyboard.press('Enter')
    const panel = page.getByRole('complementary', {name:'스레드',exact:true})
    await expect(panel).toBeVisible()
    const containerWidth = await panel.evaluate(el => el.closest('.\\@container').clientWidth)
    const wide = containerWidth >= 768
    const main = page.getByRole('region', {name:'룸 대화',exact:true})
    if (wide) await expect(main).toBeVisible()
    else await expect(main).toBeHidden()
    const detail = panel.locator('[data-room-assignment-id="'+assignment+'"] [data-room-action="open-assignment"]').first()
    await detail.focus()
    await page.keyboard.press('Enter')
    const dialog = page.getByRole('dialog', {name:'배정 상세'})
    await expect(dialog).toBeVisible()
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
    await page.goBack()
    await expect(dialog).toBeHidden()
    await expect(panel).toBeVisible()
    await panel.getByRole('button',{name:'룸 대화로 돌아가기'}).focus()
    await page.keyboard.press('Escape')
    await expect(open).toBeFocused()
    try {
      await expect(open).toBeInViewport()
    } catch (error) {
      const geometry = await open.evaluate(el => {
        const result = []
        for (let n = el; n; n = n.parentElement) {
          const rect = n.getBoundingClientRect()
          result.push([n.tagName, n.getAttribute('role'), Math.round(rect.x), Math.round(rect.y),
            Math.round(rect.width), Math.round(rect.height), n.scrollTop, n.clientHeight, n.scrollHeight,
            getComputedStyle(n).overflowY])
        }
        return result
      })
      console.error('Thread Back viewport', JSON.stringify({width, containerWidth, geometry}))
      throw error
    }
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
    layout.push({width, containerWidth, wide})
  }
  assert.deepEqual(layout.map(r=>r.wide), [true,false,false])
  await user.page.setViewportSize(viewport)
  const threadPage = user.page
  await openRoom(user, state.room)
  await roomRow(threadPage, message).locator('[data-room-action="thread"]').click()
  const threadRows = threadPage.getByRole('region', {name:'스레드 답글'})
  await expect(threadRows.locator('[data-moldy-message-id="'+message+'"]')).toBeVisible()
  const taskPage = await user.context.newPage()
  await taskPage.goto(roomPath(state.room) + '?msg=' + message + '&panel=assignment:' + assignment, {waitUntil:'domcontentloaded'})
  const task = taskPage.getByRole('dialog', {name:'배정 상세'})
  await expect(task).toBeVisible({timeout:45000})
  await expect(task.locator('[data-room-result-id]').first()).toBeVisible({timeout:45000})
  await expect(taskPage).toHaveURL(url => url.searchParams.get('panel') === 'assignment:' + assignment)
  const deleted = await owner.context.request.delete(state.second_api_url + '/api/grants/' + grant, {headers: owner.headers})
  assert.equal(deleted.status(), 204)
  const base = state.api_url + '/api/rooms/' + state.room
  for (const path of ['/history?thread=' + message, '/assignments/' + assignment + '/snapshot']) {
    await expect.poll(async () => (await user.context.request.get(base + path)).status(), {timeout:45000}).toBe(404)
  }
  for (const page of [threadPage, taskPage]) {
    await expect(page.locator('[data-moldy-message-id="'+message+'"]')).toHaveCount(0, {timeout:45000})
    await expect(page.getByText('배정 내용 검토',{exact:true})).toHaveCount(0)
  }
  await expect(task.locator('[data-room-result-id]')).toHaveCount(0)
  await threadPage.goto(roomPath(sibling))
  await expect(roomRow(threadPage,siblingMessage)).toBeVisible()
  await expect(threadPage.locator('[data-moldy-message-id="'+message+'"]')).toHaveCount(0)
  writeFileSync(state.evidence, JSON.stringify({ layout, mountedPanels: 2, revokedApiReads: 2, retainedBodies: 0, siblingVisible: 1 })+'\n')
} finally {
  await browser.close()
}
