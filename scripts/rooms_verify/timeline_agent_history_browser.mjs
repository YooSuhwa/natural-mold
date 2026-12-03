import {createHash} from 'node:crypto'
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
  const [agent,oldId,newId,oldFile,newFile,digest]=state.ids
  await openRoom(session,state.room)
  await page.getByRole('tab',{name:'참여자',exact:true}).click()
  await page.locator('[data-room-history-agent="'+agent+'"]').click()
  await expect(page).toHaveURL(url=>url.searchParams.get('panel')==='agent:'+agent)
  const history=page.getByRole('dialog')
  await history.getByRole('button',{name:'이전 배정',exact:true}).click()
  const row=history.locator('[data-room-history-assignment="'+oldId+'"]')
  await expect(row.getByText('이전 담당 이력 확인')).toBeVisible()
  assert.equal(await history.locator('[data-room-history-assignment="'+newId+'"]').count(),0)
  const file=row.getByRole('button',{name:/result\.md/})
  await expect(file).toHaveCount(1)
  await file.click()
  const preview=page.locator('[data-moldy-preview-version-id="'+oldFile+'"]')
  await expect(preview).toBeVisible()
  assert.equal(createHash('sha256').update(await preview.textContent()).digest('hex'),digest)
  assert.equal(await page.locator('[data-moldy-preview-version-id="'+newFile+'"]').count(),0)
  await page.keyboard.press('Escape')
  await expect(preview).toHaveCount(0)
  await row.getByRole('button',{name:'작업 내역 열기'}).click()
  await expect(page).toHaveURL(url=>url.searchParams.get('panel')==='assignment:'+oldId)
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth))
  assert.equal(session.browserErrors.length,0)
  writeFileSync(state.evidence,JSON.stringify({width:390,previous_attempt_link:true,approved_file_digest:true})+'\n')
}finally{await browser.close()}
