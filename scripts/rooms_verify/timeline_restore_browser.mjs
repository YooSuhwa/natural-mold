import { checkRestoreChanges } from './timeline_restore_stress.mjs'
import assert from 'node:assert/strict'
import { readFileSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { browserSession, roomPath, roomRegion, roomRow } from './timeline_browser_session.mjs'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = frontend('@playwright/test')
const state = JSON.parse(readFileSync(process.argv[2]))
const browser = await chromium.launch()
try {
  const session = await browserSession(browser,state,state.requester,state.api_url,{width:1280,height:900})
  const {page, browserErrors} = session
  const reads = []
  const history = []
  page.on('request', request => {
    const u = new URL(request.url())
    if (request.method() === 'POST' && u.pathname.endsWith('/read')) reads.push(true)
    if (u.pathname.endsWith('/history') || u.pathname.endsWith('/snapshot')) {
      history.push({route:u.pathname.split('/').at(-1), around:u.searchParams.get('around'), firstUnread:u.searchParams.has('first_unread')})
    }
  })
  const evidence = []
  const middle = Math.floor(state.ids.length/2)
  const target = state.ids[middle]
  for (const width of [1280,390]) {
    await page.setViewportSize({width,height:900})
    // Enter with an explicit link, then return to the same tab without the message override.
    await page.goto(roomPath(state.room)+'?msg='+target)
    const view = roomRegion(page)
    const anchor = roomRow(page,target)
    await expect(anchor).toBeAttached()
    const position = () => anchor.evaluate(el=>el.getBoundingClientRect().top-el.closest('[data-room-read-viewport]').getBoundingClientRect().top)
    await expect.poll(async()=>Math.abs(await position()),{timeout:10000}).toBeLessThanOrEqual(4)
    const count = await view.locator('article[data-moldy-message-id]').count()
    assert(count <= 200)
    await page.evaluate(() => window.history.replaceState(null,'',window.location.pathname))
    await view.hover()
    await page.mouse.wheel(0,27)
    await expect.poll(position).toBeLessThan(-8)
    await page.waitForTimeout(450)
    const before = await position()
    history.length = 0
    await page.reload()
    await expect(anchor).toBeAttached()
    await expect.poll(async()=>Math.abs(await position()-before),{timeout:10000}).toBeLessThanOrEqual(4)
    const error = Math.abs(await position()-before)
    assert.deepEqual(history,[{route:'history',around:target,firstUnread:false}])
    assert.equal(reads.length,0)
    evidence.push({width,rows:count,offsetError:error,initialHistoryPages:history.length})
  }
  const root = state.ids[middle-39]
  const reply = state.ids[middle]
  await page.goto(roomPath(state.room)+'?thread='+root+'&msg='+reply)
  const panel = page.getByRole('region',{name:'스레드 답글'})
  const row = panel.locator('[data-moldy-message-id="'+reply+'"]')
  const offset = () => row.evaluate(el=>el.getBoundingClientRect().top-el.closest('[data-room-read-viewport]').getBoundingClientRect().top)
  await expect(row).toBeAttached()
  await expect.poll(async()=>Math.abs(await offset())).toBeLessThanOrEqual(4)
  await panel.hover()
  await page.mouse.wheel(0,23)
  await expect.poll(offset).toBeLessThan(-8)
  await page.waitForTimeout(450)
  const saved = await offset()
  await page.evaluate(()=>{const url=new URL(location.href);url.searchParams.delete('msg');window.history.replaceState(null,'',url)})
  await page.reload()
  await expect(row).toBeAttached()
  await expect.poll(async()=>Math.abs(await offset()-saved)).toBeLessThanOrEqual(4)
  const threadError = Math.abs(await offset()-saved)
  const restorationReads = reads.length
  assert.equal(restorationReads,0)
  const changes = []
  for (const width of [1280,390]) changes.push(await checkRestoreChanges(session,state,width))
  assert.equal(browserErrors.length,0)
  writeFileSync(state.evidence, JSON.stringify({fixtureRows:state.ids.length,locations:evidence,threadOffsetError:threadError,automaticReadRequests:restorationReads,changes})+'\n')
} finally {
  await browser.close()
}
