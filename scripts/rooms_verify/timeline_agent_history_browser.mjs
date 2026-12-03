import assert from 'node:assert/strict'
import {readFileSync,writeFileSync} from 'node:fs'
import {createRequire} from 'node:module'
import {browserSession,openRoom} from './timeline_browser_session.mjs'
const require=createRequire(new URL('../../frontend/package.json',import.meta.url))
const {chromium,expect}=require('@playwright/test')
const state=JSON.parse(readFileSync(process.argv[2]))
const browser=await chromium.launch()
try{
  const session=await browserSession(browser,state,state.requester,state.api_url,{width:390,height:844})
  const {page}=session
  const [agent,oldId,newId]=state.ids
  await openRoom(session,state.room)
  await page.getByRole('tab',{name:'참여자',exact:true}).click()
  await page.locator('[data-room-history-agent="'+agent+'"]').click()
  await expect(page).toHaveURL(url=>url.searchParams.get('panel')==='agent:'+agent)
  const history=page.getByRole('dialog')
  await history.getByRole('button',{name:'이전 배정',exact:true}).click()
  const row=history.locator('[data-room-history-assignment="'+oldId+'"]')
  await expect(row.getByText('이전 담당 이력 확인')).toBeVisible()
  assert.equal(await history.locator('[data-room-history-assignment="'+newId+'"]').count(),0)
  await row.getByRole('button',{name:'작업 내역 열기'}).click()
  await expect(page).toHaveURL(url=>url.searchParams.get('panel')==='assignment:'+oldId)
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth))
  assert.equal(session.browserErrors.length,0)
  writeFileSync(state.evidence,JSON.stringify({width:390,previous_attempt_link:true})+'\n')
}finally{await browser.close()}
