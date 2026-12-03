import assert from 'node:assert/strict'
import {readFileSync,writeFileSync} from 'node:fs'
import {createRequire} from 'node:module'
import {browserSession,openRoom,roomRegion,roomRow} from './timeline_browser_session.mjs'
const {chromium,expect}=createRequire(new URL('../../frontend/package.json',import.meta.url))('@playwright/test')
const state=JSON.parse(readFileSync(process.argv[2]))
const [b,ma,mb]=state.ids
const browser=await chromium.launch()
try {
  const session=await browserSession(browser,state,state.requester,state.api_url,{width:1440,height:900})
  const {page}=session
  await openRoom(session,state.room)
  const thread=id=>page.getByRole('complementary',{name:'스레드',exact:true}).locator('[data-moldy-message-id="'+id+'"]')
  const offset=id=>roomRow(page,id).evaluate(el=>el.getBoundingClientRect().top-el.closest('[data-room-read-viewport]').getBoundingClientRect().top)
  const switchTo=async id=>{
    await page.locator('[data-sidebar] a[data-room-link][href="/projects/'+id+'"]').first().click()
    await expect(page).toHaveURL(u=>u.pathname==='/projects/'+id)
  }
  const openAt=async id=>{
    const row=roomRow(page,id)
    await row.scrollIntoViewIfNeeded()
    await row.locator('[data-room-action="thread"]').click()
    await expect(thread(id)).toBeVisible()
    const view=roomRegion(page)
    await view.hover()
    await page.mouse.wheel(0,35)
    await page.waitForTimeout(500)
    return await offset(id)
  }
  const aOffset=await openAt(ma)
  await switchTo(b)
  const bOffset=await openAt(mb)
  async function restored(id,expected){
    await expect(page).toHaveURL(u=>u.searchParams.get('thread')===id)
    await expect(thread(id)).toBeVisible()
    await expect.poll(async()=>Math.abs(await offset(id)-expected)).toBeLessThanOrEqual(4)
    return Math.abs(await offset(id)-expected)
  }
  await switchTo(state.room)
  const aError=await restored(ma,aOffset)
  await page.reload()
  const reloadError=await restored(ma,aOffset)
  await page.goBack()
  const backError=await restored(mb,bOffset)
  await switchTo(state.room)
  await restored(ma,aOffset)
  await page.getByRole('complementary',{name:'스레드',exact:true}).getByRole('button',{name:'룸 대화로 돌아가기'}).click()
  await expect(page).toHaveURL(u=>u.pathname==='/projects/'+state.room && !u.searchParams.has('thread'))
  await switchTo(b)
  await restored(mb,bOffset)
  await switchTo(state.room)
  await expect(roomRegion(page)).toBeVisible()
  assert.equal(new URL(page.url()).searchParams.has('thread'),false)
  assert.equal(session.browserErrors.length,0)
  writeFileSync(state.evidence, JSON.stringify({rooms:2,aError,reloadError,backError,closedStayedClosed:true})+'\n')
}finally{await browser.close()}
