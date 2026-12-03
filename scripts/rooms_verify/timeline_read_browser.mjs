import assert from 'node:assert/strict'
import { readFileSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { browserSession, openRoom, roomRegion, roomRow } from './timeline_browser_session.mjs'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = frontend('@playwright/test')
const state = JSON.parse(readFileSync(process.argv[2]))
const browser = await chromium.launch()
try {
  const session = await browserSession(browser, state, state.requester, state.api_url, {width:1280,height:900})
  const { page } = session
  const reports = []
  page.on('request', request => {
    if (request.method() === 'POST' && new URL(request.url()).pathname === '/api/rooms/'+state.room+'/read') {
      const data = request.postDataJSON()
      reports.push({all:data.markAll === true, ids:data.observed?.map(row=>row.messageId) ?? []})
    }
  })
  await openRoom(session,state.room)
  for (const id of state.ids) await expect(roomRow(page,id)).toBeVisible()
  const outside = page.locator('a[href="/projects"]').first()
  await outside.focus()
  await expect(outside).toBeFocused()
  await page.waitForTimeout(1700)
  assert.equal(reports.length,0)
  await roomRegion(page).focus()
  await page.waitForTimeout(120)
  await outside.focus()
  await page.waitForTimeout(1350)
  assert.equal(reports.length,0)
  await roomRegion(page).scrollIntoViewIfNeeded()
  await roomRegion(page).focus()
  await expect.poll(()=>reports.flatMap(r=>r.ids).sort(),{timeout:12000}).toEqual([...state.ids].sort())
  assert.equal(reports.some(r=>r.all),false)
  await page.goto('/projects')
  const card = page.locator('div.relative').filter({has:page.locator('a[data-room-link][href="/projects/'+state.room+'"]')}).last()
  await card.getByRole('button').click()
  const mark = page.getByRole('menuitem',{name:'읽음으로 표시',exact:true})
  await expect(mark).toBeEnabled()
  assert.equal(reports.some(r=>r.all),false)
  const response = page.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/read'))
  await mark.click()
  assert.equal((await response).status(),204)
  assert.equal(reports.filter(r=>r.all).length,1)
  assert.equal(session.browserErrors.length,0)
  writeFileSync(state.evidence,JSON.stringify({unfocused_reports:0,brief_focus_reports:0,visible_row_reports:state.ids.length,explicit_marks:1})+'\n')
} finally {
  await browser.close()
}
