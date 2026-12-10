import assert from 'node:assert/strict'
import { readFileSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { browserSession, openRoom } from './timeline_browser_session.mjs'

const require = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = require('@playwright/test')
const state = JSON.parse(readFileSync(process.argv[2]))
const [proposal, message, assignment, notice] = state.ids
const browser = await chromium.launch()
try {
  const {page, ...rest} = await browserSession(browser, state, state.requester, state.api_url, {width:1280,height:900})
  const marks = []
  page.on('request', r => {
    if (r.method() === 'POST' && new URL(r.url()).pathname === '/api/notifications/'+notice+'/read') marks.push(new URL(r.url()).searchParams.get('item_id'))
  })
  await page.getByTestId('notifications-bell').click()
  const target = page.locator('[data-notification-id="'+notice+'"]')
  await expect(target).toBeVisible()
  let release
  const hold = new Promise(resolve => {release=resolve})
  await page.route(u => u.pathname.endsWith('/work-items') && u.searchParams.get('proposal')===proposal, async route => {await hold;await route.continue()})
  await target.click()
  await expect(page).toHaveURL(u => u.searchParams.get('notice') === notice)
  assert.equal(marks.length,0)
  release()
  await expect(page.getByRole('dialog').locator('[data-room-notice-item="'+proposal+'"]')).toBeVisible()
  await expect.poll(()=>marks.length).toBe(1)
  assert.deepEqual(marks,[proposal])
  await openRoom({page,...rest},state.room)
  const launch = page.getByRole('button',{name:'업무 현황',exact:true})
  await launch.click()
  const work = page.getByRole('dialog',{name:'업무 현황'})
  const row = work.locator('[data-room-work-target="'+proposal+'"]')
  await expect(work.getByRole('region',{name:'내 응답 대기 1건',exact:true})).toBeVisible()
  await expect(row.getByText('공유 초안 업무 검토',{exact:true})).toBeVisible()
  await expect(row.getByText(/내 연결 사용/)).toBeVisible()
  await expect(row.getByText(/예상 비용/)).toBeVisible()
  await row.getByRole('button',{name:'요청 스레드 열기'}).click()
  await expect(page).toHaveURL(url=>url.searchParams.get('thread')===message)
  await page.goBack()
  await expect(row).toBeVisible()
  await page.setViewportSize({width:390,height:844})
  await row.getByRole('button',{name:'작업 내역 열기'}).click()
  await expect(page).toHaveURL(url=>url.searchParams.get('panel')==='assignment:'+assignment)
  await expect(page.getByRole('dialog')).toBeVisible()
  await page.goBack()
  await expect(row).toBeVisible()
  await page.reload()
  await expect(row).toBeVisible()
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth))
  let sends=0
  page.on('request',r=>{
    if(r.method()==='POST' && r.url().endsWith('/commands') &&
       r.postDataJSON()?.forwardedProps?.moldy?.operation==='room_decide_assignment') sends++
  })
  await row.getByRole('button',{name:'제안 거절'}).click()
  await expect(work.getByRole('region',{name:'내 응답 대기 0건',exact:true})).toBeVisible()
  assert.equal(sends,1)
  assert.equal(rest.browserErrors.length,0)
  writeFileSync(state.evidence, JSON.stringify({desktop:1280,mobile:390,thread_back:true,assignment_back:true,queue_reload:true,proposal_decisions:sends,proposal_notice_marks:marks.length})+'\n')
} finally {
  await browser.close()
}
