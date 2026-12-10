import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { browserSession, openRoom, roomRegion } from './timeline_browser_session.mjs'
const local = createRequire(new URL('../../frontend/package.json', import.meta.url))
const {chromium,expect} = local('@playwright/test')
const state=JSON.parse(await readFile(process.argv[2],'utf8'))
const browser=await chromium.launch()
try {
  const session=await browserSession(browser,state,state.manager,state.api_url,{width:1280,height:900})
  const {page,context}=session
  await openRoom(session,state.room_id)
  await page.getByRole('link',{name:'예약과 웹훅',exact:true}).first().click()
  await page.getByLabel('고정 담당 에이전트').selectOption(state.fixed_agent)
  await page.getByLabel('이름',{exact:true}).fill('검수 웹훅')
  await page.getByLabel('담당자에게 보낼 요청').fill('E2E_ROOM_HANDOFF_STABLE')
  await page.getByLabel('실행 한 건의 비용 한도(USD)').fill('1')
  await page.getByLabel('시작 방식').selectOption('webhook')
  const created=page.waitForResponse(r=>r.url().endsWith('/automations') && r.request().method()==='POST')
  await page.getByRole('button',{name:'등록',exact:true}).click()
  const response=await created
  assert.equal(response.status(),201)
  const {automation,token}=await response.json()
  await expect(page.getByRole('heading',{name:'웹훅 연결 정보'})).toBeVisible()
  await page.getByRole('button',{name:'토큰 닫기'}).click()
  const occurrence=await context.request.post(state.second_api_url+'/hooks/rooms/'+automation.id,{headers:{Authorization:'Bearer '+token},data:{event_id:'native-browser'}})
  assert.equal(occurrence.status(),202)
  await page.reload()
  await page.getByRole('link',{name:/검수 웹훅.*룸에서 요청 열기/}).click()
  await expect(roomRegion(page).getByText('웹훅으로 시작',{exact:true}).first()).toBeVisible({timeout:45000})
  await expect(roomRegion(page).getByText('E2E_ROOM_HANDOFF_STABLE',{exact:true}).first()).toBeVisible()
  await page.goto('/always-on/'+state.room_id)
  await page.getByRole('button',{name:'키 철회'}).click()
  await expect(page.getByText(/검수 웹훅.*철회됨/)).toBeVisible()
  await writeFile(state.evidence,JSON.stringify({createdInRoomSession:true,oneTimeTokenDisplayed:true,originalRoomMessageOpened:true,sourceLabelVisible:true,revokedInBrowser:true}))
} finally { await browser.close() }
