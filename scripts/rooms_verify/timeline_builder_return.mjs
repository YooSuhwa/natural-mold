import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { browserSession, openRoom, roomForm } from './timeline_browser_session.mjs'

const { chromium, expect } = createRequire(new URL('../../frontend/package.json', import.meta.url))('@playwright/test')
const config = JSON.parse(await readFile(process.argv[2], 'utf8'))
const browser = await chromium.launch()
const timeout = { timeout: 45_000 }
let phase = 'open'
try {
  const actor = await browserSession(browser, config, config.manager, config.second_api_url, { width: 1280, height: 900 })
  await openRoom(actor, config.room)
  const { page } = actor
  const form = roomForm(page)
  const text = '신규 룸 담당자가 필요한 요청'
  const forPeer = config.ids.length === 1
  if (forPeer) {
    await page.getByRole('button', { name: '업무 현황', exact: true }).click()
  } else {
    await form.getByRole('textbox').fill(text)
    await form.getByRole('button', { name: '에이전트에게 요청' }).click()
    await form.getByRole('button', { name: '보내기', exact: true }).click()
  }
  phase = 'start_builder'
  await page.getByRole('button', { name: '새 에이전트 만들기' }).click()
  await page.waitForURL(url => url.pathname === '/agents/new/conversational' && !!url.searchParams.get('sessionId'), timeout)
  const url = new URL(page.url())
  assert.deepEqual([...url.searchParams.keys()], ['sessionId'])
  const session = url.searchParams.get('sessionId')
  const status = await actor.context.request.get(actor.base + '/api/builder/' + session)
  assert.equal((await status.json()).has_room_return, true)
  const dto = await actor.context.request.get(actor.base + '/api/builder/' + session + '/room-return')
  assert.equal(dto.status(), 200)
  const target = await dto.json()
  assert.equal(target.room_id, config.room)
  assert.equal(target.message, text)
  assert.equal(target.agent_id, null)
  assert.equal(target.own_request, !forPeer)
  if (forPeer) assert.equal(target.message_id, config.ids[0])
  phase = 'builder_questions'
  const options = page.getByRole('listbox')
  await options.getByRole('option').first().click(timeout)
  await page.getByRole('button', { name: '다음', exact: true }).click()
  await options.getByRole('option', { name: '전문적으로' }).click()
  await page.getByRole('button', { name: '다음', exact: true }).click()
  await options.getByRole('option', { name: '자세한 설명' }).click()
  await page.getByRole('button', { name: '완료', exact: true }).click()
  phase = 'builder_approvals'
  for (const title of ['도구 추천', '미들웨어 추천', '시스템 프롬프트']) {
    await expect(page.getByText(title, { exact: true }).first()).toBeVisible(timeout)
    await page.getByRole('button', { name: '승인하고 진행', exact: true }).click()
  }
  await page.getByRole('button', { name: '최종 승인', exact: true }).click()
  phase = 'return_and_invite'
  await page.waitForURL(url => url.pathname === '/projects/' + config.room && url.searchParams.get('builderSession') === session, timeout)
  const dialog = page.getByRole('dialog', { name: '업무 현황' })
  await dialog.getByRole('button', { name: '이 룸에 초대', exact: true }).click(timeout)
  await dialog.getByRole('button', { name: forPeer ? '내 이름으로 새 작업' : '원래 요청에 배정', exact: true }).click(timeout)
  await expect(dialog.getByText('룸으로 가져올 에이전트를 만들었습니다.')).toHaveCount(0, timeout)
  const settled = await actor.context.request.get(actor.base + '/api/builder/' + session + '/room-return')
  assert.equal(settled.status(), 200)
  const finalTarget = await settled.json()
  assert.equal(finalTarget.open, forPeer)
  await writeFile(config.evidence, JSON.stringify({ builder_session:1, original_request_preserved:true, source_identifiers_in_builder_url:0, confirmed_invites:1, agent:finalTarget.agent_id, assigned:true, original_open:forPeer }))
  await actor.wire.close()
} catch (error) {
  await writeFile(config.evidence, JSON.stringify({ status:'failed', phase }))
  throw error
} finally { await browser.close() }
