import assert from 'node:assert/strict'
import { readFile, unlink, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { browserSession, openRoom, roomRegion } from './timeline_browser_session.mjs'

const local = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = local('@playwright/test')
const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
const browser = await chromium.launch()
const timing = { timeout: 90_000 }
let step = 'login'
try {
  const [desktop, mobile] = await Promise.all([
    browserSession(browser, state, state.requester, state.api_url, {width:1280,height:900}),
    browserSession(browser, state, state.manager, state.second_api_url, {width:390,height:844}),
  ])
  const viewers = [desktop,mobile]
  const thread = (session, marker) => roomRegion(session.page).locator('[data-moldy-message-id]')
    .filter({hasText: new RegExp('E2E_ROOM_PEER_DELEGATE [a-f0-9-]+ ' + marker)})
  step = 'open'
  await Promise.all(viewers.map(s => openRoom(s,state.room_id)))
  await writeFile(state.ready,'',{flag:'wx',mode:0o600})
  step = 'question'
  for (const session of viewers) {
    const row = thread(session,'ALPHA')
    await expect(row).toHaveCount(1,timing)
    const exchange = row.locator('[data-room-peer-exchange]')
    await expect(exchange.getByText(/^질문 · /)).toBeVisible(timing)
    await expect(exchange.getByText(/^회신 · /)).toHaveCount(0)
  }
  step = 'refresh'
  await desktop.page.reload({waitUntil:'domcontentloaded'})
  await expect(thread(desktop,'ALPHA').getByText(/^질문 · /)).toBeVisible(timing)
  step = 'disconnect'
  await mobile.context.setOffline(true)
  try {
    await expect.poll(() => mobile.page.evaluate(() => navigator.onLine)).toBe(false)
    await unlink(state.barrier)
    await expect(thread(desktop,'ALPHA').getByText(/^회신 · /)).toBeVisible(timing)
  } finally {
    await mobile.context.setOffline(false)
  }
  step = 'reconnect'
  await expect(thread(mobile,'ALPHA').getByText(/^회신 · /)).toBeVisible(timing)
  for (const session of viewers) {
    const alpha = thread(session,'ALPHA')
    const beta = thread(session,'BETA')
    await expect(alpha.locator('[data-room-peer-exchange]')).toHaveCount(1,timing)
    await expect(alpha.getByText(/^질문 · /)).toHaveCount(1)
    await expect(beta.locator('[data-room-peer-exchange]')).toHaveCount(session===mobile?1:0,timing)
    if (session===mobile) await expect(beta.getByText(/^회신 · /)).toBeVisible(timing)
    const ids = await roomRegion(session.page).locator('[data-moldy-message-id]').evaluateAll(
      rows=>rows.map(el=>el.getAttribute('data-moldy-message-id')))
    assert.equal(new Set(ids).size,ids.length)
    assert.equal(session.browserErrors.length,0)
    session.wire.report()
  }
  step = 'detail'
  await thread(desktop,'ALPHA').getByRole('button',{name:'동료 작업 보기',exact:true}).click()
  await expect.poll(()=>new URL(desktop.page.url()).searchParams.get('assignment'),timing).toBeTruthy()
  await writeFile(state.evidence,JSON.stringify({desktop_width:1280,mobile_width:390,
    private_exchange_visible_to_other:0,desktop_refreshes:1,mobile_reconnections:1,child_detail_opened:1}))
} catch (error) {
  throw new Error('Parallel peer browser failed at '+step+' ('+error.name+')')
} finally {
  await browser.close()
}
