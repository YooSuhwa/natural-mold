import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { browserSession, openRoom, roomForm, roomRegion } from './timeline_browser_session.mjs'

const local = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = local('@playwright/test')
const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
const browser = await chromium.launch()
const timing = { timeout: 105_000 }
try {
  const requester = await browserSession(browser, state, state.requester, state.api_url, {width:1280,height:900})
  const {page} = requester
  await openRoom(requester, state.room_id)
  const composer = roomForm(page)
  const final = composer.getByLabel('최종본 담당')
  await expect(final).toHaveCount(0)
  for (const agent of [state.private_agent, state.final_agent]) {
    await composer.getByRole('button', {name:'참여자 멘션'}).click()
    await page.locator(`[role=option][data-moldy-participant-id="${agent}"]`).click()
    await expect(composer.locator(`[data-moldy-recipient-id="${agent}"]`)).toBeVisible()
  }
  await expect(final).toHaveValue('')
  await final.selectOption(state.final_agent)
  await composer.getByRole('textbox',{name:'룸에 보낼 메시지'}).fill('E2E_ROOM_HANDOFF_STABLE')
  const [sent] = await Promise.all([
    page.waitForResponse(r => r.request().method() === 'POST' && r.url().endsWith('/commands')),
    composer.getByRole('button', {name:'보내기', exact:true}).click(),
  ])
  assert.equal(sent.status(), 200)
  assert.equal(sent.request().postDataJSON().forwardedProps.moldy.aggregateAgentId, state.final_agent)
  const room = roomRegion(page)
  const contribution = room.locator('article[data-room-assignment-id]').filter({hasText:'중간 결과'})
  await expect(contribution).toContainText('공개하면 다음 담당자가 작업을 시작합니다.',timing)
  await contribution.locator('[data-room-action="open-assignment"]').click()
  const detail = page.getByRole('dialog')
  await detail.getByRole('button', {name:'룸에 결과 공개',exact:true}).click()
  await detail.getByRole('button', {name:'공개하기',exact:true}).click()
  await expect(detail.getByText('공개된 결과',{exact:true})).toBeVisible(timing)
  await page.keyboard.press('Escape')
  const result = room.locator('article[data-room-assignment-id][data-room-assignment-status="completed"]').filter({hasText:'최종 결과'})
  await expect(result).toHaveCount(1,timing)
  await expect(result.getByRole('button',{name:'결과 메시지로 이동'})).toBeVisible(timing)
  await writeFile(state.evidence, JSON.stringify({ defaultIndependent:true,selectedFinalAgent:true,privateWaitVisible:true,publicationConfirmed:true,finalCompleted:1 }))
} finally {
  await browser.close()
}
