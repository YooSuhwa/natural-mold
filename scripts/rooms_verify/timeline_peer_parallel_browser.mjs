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
  step = 'pending-thread'
  const pendingRow = thread(desktop,'ALPHA')
  await expect(pendingRow.getByText(/^질문 · /)).not.toContainText('E2E_ROOM_PEER_COUNT ALPHA')
  await expect(pendingRow.locator('[data-room-peer-exchange] time')).toHaveCount(1)
  await pendingRow.getByRole('button',{name:'스레드 열기',exact:true}).click()
  const pendingPanel = desktop.page.getByRole('complementary',{name:'스레드',exact:true})
  const pendingHistory = pendingPanel.locator('details').filter({hasText:'회신 대기'})
  await expect(pendingHistory.getByText(/^질문 · /)).toContainText('E2E_ROOM_PEER_COUNT ALPHA',timing)
  await expect(pendingHistory.getByText(/^질문 · /)).toBeVisible(timing)
  await pendingPanel.getByRole('button',{name:'룸 대화로 돌아가기',exact:true}).click()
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
  const scope = '/api/rooms/' + state.room_id
  const snapshot = await desktop.context.request.get(desktop.base + scope + '/snapshot')
  assert.equal(snapshot.status(), 200)
  const row = thread(desktop,'ALPHA')
  const messageId = await row.getAttribute('data-moldy-message-id')
  const parent = (await snapshot.json()).assignments.find(a => a.messageId === messageId && a.peerExchanges?.length)
  const child = parent?.peerExchanges[0].detailAssignmentId
  assert.ok(child && child !== parent.id)
  await row.getByRole('button', {name:'스레드 열기',exact:true}).click()
  const threadPanel = desktop.page.getByRole('complementary', {name:'스레드',exact:true})
  const history = threadPanel.locator('details').filter({hasText:'동료 협업 내역'})
  const toggle = history.locator('summary')
  await expect(toggle).toBeVisible(timing)
  const openChild = history.getByRole('button',{name:'동료 작업 보기',exact:true})
  await expect(openChild).toBeHidden(timing)
  await toggle.click()
  await expect(openChild).toBeVisible(timing)
  await expect(history.getByText(/^질문 · /)).toContainText('E2E_ROOM_PEER_COUNT ALPHA')
  await expect(history.getByText(/^회신 · /)).toContainText('Reviewed ALPHA.')
  await expect(thread(mobile,'ALPHA').getByText(/^회신 · /)).not.toContainText('Reviewed ALPHA.')
  await toggle.click()
  await expect(openChild).toBeHidden(timing)
  await toggle.click()
  const [detail] = await Promise.all([
    desktop.page.waitForResponse(res => new URL(res.url()).pathname === scope + '/assignments/' + child + '/snapshot'),
    openChild.click(),
  ])
  assert.equal(detail.status(),200)
  assert.equal((await detail.json()).assignmentId,child)
  const panel = desktop.page.getByRole('dialog', {name:'배정 상세',exact:true})
  await expect(panel).toBeVisible(timing)
  await expect.poll(()=>desktop.wire.report().startedDetails,timing).toBeGreaterThan(0)
  await desktop.page.keyboard.press('Escape')
  await expect(panel).toBeHidden(timing)
  await writeFile(state.evidence,JSON.stringify({desktop_width:1280,mobile_width:390,
    private_exchange_visible_to_other:0,desktop_refreshes:1,mobile_reconnections:1,child_detail_opened:1,thread_history_expanded:2,thread_history_collapsed:1,pending_thread_open:1}))
} catch (error) {
  throw new Error('Parallel peer browser failed at '+step+' ('+error.name+')')
} finally {
  await browser.close()
}
