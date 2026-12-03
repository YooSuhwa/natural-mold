import assert from 'node:assert/strict'
import { readFileSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { browserSession, roomPath, roomRegion, roomRow } from './timeline_browser_session.mjs'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = frontend('@playwright/test')
const state = JSON.parse(readFileSync(process.argv[2]))
const browser = await chromium.launch()
try {
  const {page, browserErrors} = await browserSession(browser,state,state.requester,state.api_url,{width:1280,height:900})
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
  const target = state.ids[50]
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
  assert.equal(browserErrors.length,0)
  writeFileSync(state.evidence, JSON.stringify({fixtureRows:state.ids.length,locations:evidence,automaticReadRequests:reads.length})+'\n')
} finally {
  await browser.close()
}
