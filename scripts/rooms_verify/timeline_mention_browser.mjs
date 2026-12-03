import assert from 'node:assert/strict'
import {readFileSync,writeFileSync} from 'node:fs'
import {createRequire} from 'node:module'
import {browserSession} from './timeline_browser_session.mjs'
const require=createRequire(new URL('../../frontend/package.json',import.meta.url))
const {chromium,expect}=require('@playwright/test')
const state=JSON.parse(readFileSync(process.argv[2]))
const browser=await chromium.launch()
try{
  const session=await browserSession(browser,state,state.requester,state.api_url,{width:1280,height:900})
  const {page}=session
  const [notice,message,other,thread]=state.ids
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
  assert.equal(session.browserErrors.length,0)
  writeFileSync(state.evidence,JSON.stringify({before_target:0,displayed_target_marks:1,other_marks:0})+'\n')
}finally{await browser.close()}
