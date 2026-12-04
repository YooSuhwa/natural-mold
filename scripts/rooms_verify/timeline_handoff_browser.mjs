import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { browserSession, openRoom, roomRegion } from './timeline_browser_session.mjs'

const local = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = local('@playwright/test')
const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
const browser = await chromium.launch()
const timing = { timeout: 75000 }
try {
  const [requester, manager] = await Promise.all([
    browserSession(browser, state, state.requester, state.api_url, { width: 1280, height: 900 }),
    browserSession(browser, state, state.manager, state.second_api_url, { width: 390, height: 844 }),
  ])
  await Promise.all([requester, manager].map(session => openRoom(session, state.room_id)))
  if (state.team_lead) {
    await manager.page.getByRole('tab', {name: '참여자'}).click()
    const previous = manager.page.getByRole('checkbox', {name: /A 팀장 지정$/})
    const lead = manager.page.getByRole('checkbox', {name: /C 팀장 지정$/})
    for (const checkbox of [previous, lead]) {
      const [change] = await Promise.all([
        manager.page.waitForResponse(r => r.request().method() === 'PATCH' && r.url().includes('/agents/')),
        checkbox.check(),
      ])
      assert.equal(change.status(), 200)
      await expect(checkbox).toBeChecked(timing)
    }
    await expect(previous).not.toBeChecked(timing)
    await lead.uncheck()
    await expect(lead).not.toBeChecked(timing)
    await lead.check()
    await expect(lead).toBeChecked(timing)
    await Promise.all([manager, requester].map(s => openRoom(s, state.room_id)))
    await requester.page.getByRole('tab', {name:'참여자'}).click()
    await expect(requester.page.getByRole('checkbox', {name: /팀장 지정$/})).toHaveCount(0)
    await openRoom(requester, state.room_id)
  }
  const card = session => roomRegion(session.page).locator(`[data-room-assignment-id="${state.from}"][data-room-assignment-status]`)
  for (const session of [requester, manager]) {
    await expect(card(session).getByRole('button', {name: '결과 메시지로 이동'})).toBeVisible(timing)
    await expect(roomRegion(session.page).locator(`[data-moldy-message-id="${state.result}"]`)).toContainText('Reviewed ALPHA.', timing)
  }
  const action = session => card(session).locator('summary').filter({ hasText: '결과 인계' })
  await expect(action(manager)).toHaveCount(0)
  await action(requester).click()
  if (state.team_lead) {
    await card(requester).getByLabel('맡길 작업').selectOption('aggregate')
    await expect(card(requester).getByLabel('다음 담당자')).toHaveValue(state.agent)
  } else {
    await card(requester).getByLabel('다음 담당자').selectOption(state.agent)
    await card(requester).getByLabel('맡길 작업').selectOption('review')
  }
  const [response] = await Promise.all([
    requester.page.waitForResponse(r => r.url().endsWith('/commands') && r.request().method() === 'POST'),
    card(requester).getByRole('button', { name: '이 결과로 인계' }).click(),
  ])
  assert.equal(response.status(), 200)
  const payload = response.request().postDataJSON()
  assert.equal(payload.forwardedProps.moldy.handoff.resultId, state.result)
  for (const session of [requester, manager]) {
    const next = roomRegion(session.page).locator(`[data-room-assignment-id]:not([data-room-assignment-id="${state.from}"])[data-room-assignment-status="completed"]`)
    await expect(next).toHaveCount(1, timing)
    if (state.team_lead && session === requester) {
      const source = next.getByRole('button', {name:'결과 1', exact:true})
      await expect(source).toBeVisible(timing)
      await source.click()
      await expect(roomRegion(session.page).locator(`[data-moldy-message-id="${state.result}"]`)).toBeInViewport(timing)
    }
  }
  await writeFile(state.payload, JSON.stringify(payload), { mode: 0o600 })
  await writeFile(state.evidence, JSON.stringify({ teamLead: Boolean(state.team_lead), requesterSubmitted: true, managerActionHidden: true, successorCompletedForBoth: true }))
} finally {
  await browser.close()
}
