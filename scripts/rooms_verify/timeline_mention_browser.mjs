import assert from 'node:assert/strict'
import {readFileSync,writeFileSync} from 'node:fs'
import {createRequire} from 'node:module'
import {randomUUID} from 'node:crypto'
import {browserSession,roomPath,roomRow} from './timeline_browser_session.mjs'
const require=createRequire(new URL('../../frontend/package.json',import.meta.url))
const {chromium,expect}=require('@playwright/test')
const state=JSON.parse(readFileSync(process.argv[2]))
const browser=await chromium.launch()
try{
  const session=await browserSession(browser,state,state.requester,state.api_url,{width:1280,height:900})
  const {page}=session
  const [notice,message,other,thread,deleted,oldNotice,sibling,siblingMessage]=state.ids
  await page.goto(roomPath(sibling)+'?msg='+siblingMessage)
  await expect(roomRow(page,siblingMessage)).toBeInViewport()
  const siblingOffset = () => roomRow(page,siblingMessage).evaluate(el=>el.getBoundingClientRect().top)
  const previousOffset = await siblingOffset()
  const ack=[]
  page.on('request',r=>{
    const u=new URL(r.url())
    if(r.method()==='POST' && u.pathname.endsWith('/read') && u.pathname.startsWith('/api/notifications/')) {
      ack.push([u.pathname,u.searchParams.get('message_id')])
    }
  })
  await page.getByTestId('notifications-bell').click()
  const selected=page.locator('[data-notification-id="'+notice+'"]')
  await expect(selected).toBeVisible()
  assert.equal(ack.length,0)
  // Hold the authorized history response until after navigation. No mark may precede rendering.
  let release
  const held=new Promise(resolve=>{release=resolve})
  const match=u=>u.pathname.endsWith('/history') && u.searchParams.get('around')===message
  await page.route(match,async route=>{await held;await route.continue()})
  await selected.click()
  await expect(page).toHaveURL(u=>u.searchParams.get('notice')===notice)
  assert.equal(ack.length,0)
  release()
  await expect(page.getByRole('region',{name:'스레드 답글'}).locator('[data-moldy-message-id="'+message+'"]')).toBeVisible()
  const focused=page.getByRole('region',{name:'스레드 답글'}).locator('[aria-current="location"]')
  await expect(focused).toHaveAttribute('data-moldy-message-id', message)
  const root=page.getByRole('region',{name:'룸 대화',exact:true}).locator('[data-moldy-message-id="'+thread+'"]')
  await expect(root).toBeInViewport()
  await expect.poll(()=>ack.length).toBe(1)
  assert.deepEqual(ack,[['/api/notifications/'+notice+'/read',message]])
  await page.goBack()
  await expect(page).toHaveURL(url => url.pathname === roomPath(sibling))
  await expect(roomRow(page,siblingMessage)).toBeVisible()
  await expect.poll(async()=>Math.abs(await siblingOffset()-previousOffset)).toBeLessThanOrEqual(4)
  const openTarget = async id => {
    await page.goto(roomPath(state.room)+'?thread='+thread+'&msg='+id+'&notice='+oldNotice)
    return page.getByRole('region',{name:'스레드 답글'})
  }
  const prior = await openTarget(deleted)
  await expect(prior.locator('[data-moldy-message-id="'+deleted+'"]')).toHaveAttribute('data-moldy-message-state','deleted')
  for (const id of [siblingMessage,randomUUID()]) {
    await openTarget(id)
    await expect(page.getByRole('complementary',{name:'스레드',exact:true}).getByRole('status').filter({hasText:'이 글을 열 수 없어 다른 읽기 위치로 이동했습니다.'})).toBeVisible()
    await expect(page.locator('[data-moldy-message-id="'+id+'"]')).toHaveCount(0)
  }
  assert.equal(ack.length,1)
  assert.equal(session.browserErrors.length,0)
  writeFileSync(state.evidence,JSON.stringify({before_target:0,displayed_target_marks:1,other_marks:0,backToSibling:true,deletedTombstone:true,unavailableTargets:2})+'\n')
}finally{await browser.close()}
