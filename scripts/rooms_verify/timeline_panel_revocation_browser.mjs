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
  writeFileSync(state.evidence, JSON.stringify({ mountedPanels: 2, revokedApiReads: 2, retainedBodies: 0, siblingVisible: 1 })+'\n')
} finally {
  await browser.close()
}
