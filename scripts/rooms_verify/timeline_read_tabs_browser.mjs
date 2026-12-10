import assert from 'node:assert/strict'
import { readFileSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { browserSession, roomPath, roomRegion, roomRow } from './timeline_browser_session.mjs'

const { chromium, expect } = createRequire(new URL('../../frontend/package.json', import.meta.url))('@playwright/test')
const state = JSON.parse(readFileSync(process.argv[2]))
const [early, late] = state.ids
const browser = await chromium.launch()
try {
  const session = await browserSession(browser, state, state.requester, state.api_url, { width: 1280, height: 900 })
  const first = session.page
  const read = url => url.pathname === '/api/rooms/' + state.room + '/read'
  const held = Promise.withResolvers()
  const release = Promise.withResolvers()
  const marked = first.waitForResponse(r => read(new URL(r.url())) && r.request().method() === 'POST', {timeout: 90000})
  marked.catch(() => {})
  await first.route(read, async route => {
    const batch = route.request().postDataJSON().observed
    held.resolve(batch.map(row => row.messageId))
    await release.promise
    await route.continue()
  }, { times: 1 })
  async function readAt(page, id) {
    await page.bringToFront()
    await page.goto(roomPath(state.room) + '?msg=' + id, {waitUntil:'domcontentloaded'})
    const row = roomRow(page, id)
    await expect(row).toBeVisible({timeout:30000})
    await row.evaluate(el => el.scrollIntoView({ block: 'center' }))
    await expect(row).toBeInViewport()
    await roomRegion(page).evaluate(el => el.focus({ preventScroll: true }))
  }
  await readAt(first, early)
  const earlyBatch = await held.promise
  assert.ok(earlyBatch.includes(early) && !earlyBatch.includes(late))
  const offset = () => roomRow(first, early).evaluate(el => el.getBoundingClientRect().top)
  const initial = await offset()
  await first.evaluate(() => document.activeElement.blur())
  const second = await session.context.newPage()
  const recent = second.waitForResponse(r => read(new URL(r.url())) && r.request().method() === 'POST' &&
    r.request().postDataJSON().observed?.some(row => row.messageId === late))
  recent.catch(() => {})
  const welcome = second.getByRole('dialog', {name: 'Moldy에 오신 것을 환영합니다', exact: true})
  await second.addLocatorHandler(welcome, () => welcome.getByRole('button', {name:'나중에', exact:true}).click())
  await readAt(second, late)
  assert.equal((await recent).status(), 204)
  await second.goto('/projects')
  const card = second.locator('div.relative').filter({has:second.locator('a[data-room-link][href="/projects/'+state.room+'"]')}).last()
  await card.getByRole('button').click()
  const explicit = second.waitForResponse(r => read(new URL(r.url())) && r.request().method() === 'POST' && r.request().postDataJSON().markAll)
  await second.getByRole('menuitem', {name:'읽음으로 표시',exact:true}).click()
  assert.equal((await explicit).status(), 204)
  release.resolve()
  assert.equal((await marked).status(), 204)
  const lateAckOffsetError = Math.abs(await offset() - initial)
  assert.ok(lateAckOffsetError <= 4)
  const response = await session.context.request.get(state.api_url + '/api/rooms/' + state.room + '/history', {
    params: { first_unread: 'true', bidirectional: 'true', limit: '1' },
  })
  assert.equal(response.status(), 200)
  assert.equal((await response.json()).firstUnreadId ?? null, null)
  writeFileSync(state.evidence, JSON.stringify({ tabs: 2, lateUpperReceipt: 1, lateAckOffsetError, remainingUnread: 0 }) + '\n')
} finally {
  await browser.close()
}
