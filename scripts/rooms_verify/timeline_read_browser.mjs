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
  // Cover a small patch between the sampling points with a real painted element.
  const obscured = roomRow(page,state.ids[0])
  await obscured.evaluate(row=>{
    const rect=row.getBoundingClientRect()
    const cover=document.createElement('div')
    cover.id='acceptance-reader-occlusion'
    Object.assign(cover.style,{position:'fixed',zIndex:'9999',backgroundColor:'black',
      left:(rect.left+rect.width/4)+'px',top:(rect.top+rect.height/4)+'px',width:'12px',height:'12px'})
    document.body.append(cover)
  })
  await roomRegion(page).focus()
  await page.waitForTimeout(1800)
  assert(!reports.flatMap(r=>r.ids).includes(state.ids[0]))
  await page.locator('#acceptance-reader-occlusion').evaluate(el=>el.remove())
  await roomRegion(page).focus()
  await expect.poll(()=>reports.flatMap(r=>r.ids).sort(),{timeout:12000}).toEqual([...state.ids].sort())
  assert.equal(reports.some(r=>r.all),false)
  const open = roomRow(page,state.ids[0]).locator('[data-room-action="thread"]')
  await open.click()
  await expect.poll(()=>new URL(page.url()).searchParams.get('thread')).toBe(state.ids[0])
  const thread=page.getByRole('complementary',{name:'스레드',exact:true})
  const replies=thread.getByRole('region',{name:'스레드 답글'})
  try {
    await expect(replies.locator('[data-moldy-message-id]')).toHaveCount(1)
  } catch (error) {
    console.error('Thread open', JSON.stringify({
      threadPanels: await thread.count(), regions: await replies.count(),
      unavailable: await page.getByText('이 스레드를 열 수 없습니다.', {exact:true}).count(),
      headings: await page.getByRole('heading', {name:'스레드', exact:true}).count(),
      requests: session.roomRequests, responses: session.roomResponses, errors: session.browserErrors,
    }))
    throw error
  }
  assert.equal(await replies.locator('[data-moldy-message-id="'+state.ids[1]+'"]').count(),0)
  await page.reload()
  const composer=thread.getByRole('form',{name:'룸 메시지 작성'})
  await composer.getByRole('textbox').fill('스레드에서 쓴 답글')
  await composer.getByRole('button',{name:'보내기',exact:true}).click()
  await expect(replies.getByText('스레드에서 쓴 답글',{exact:true})).toBeVisible()
  await page.setViewportSize({width:390,height:844})
  await expect(roomRegion(page)).toBeHidden()
  await expect(replies).toBeVisible()
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth))
  await thread.getByRole('button',{name:'룸 대화로 돌아가기'}).focus()
  await page.keyboard.press('Escape')
  await expect(roomRegion(page)).toBeVisible()
  assert.equal(new URL(page.url()).searchParams.has('thread'),false)
  await open.click()
  await expect(replies).toBeVisible()
  await page.goBack()
  await expect(open).toBeFocused()
  await page.setViewportSize({width:1280,height:900})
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
  writeFileSync(state.evidence,JSON.stringify({unfocused_reports:0,brief_focus_reports:0,partly_obscured_row_reports:0,visible_row_reports:state.ids.length,explicit_marks:1,thread_reload_reply:true,mobile_thread:true,back_focus_restored:true})+'\n')
} finally {
  await browser.close()
}
