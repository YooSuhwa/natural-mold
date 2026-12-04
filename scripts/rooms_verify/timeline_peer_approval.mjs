import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { browserSession, openRoom, roomRegion } from './timeline_browser_session.mjs'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = frontend('@playwright/test')
const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
const browser = await chromium.launch()
try {
  const viewport = { width: 1280, height: 900 }
  const manager = await browserSession(browser, state, state.manager, state.second_api_url, viewport)
  await openRoom(manager, state.room_id)
  const privateWait = '[data-room-wait-id="' + state.approval.approvalId + '"]'
  await expect(roomRegion(manager.page).locator(privateWait)).toHaveCount(0)
  await expect(manager.page.getByText(state.approval.peer.question, { exact: true })).toHaveCount(0)

  const requester = await browserSession(browser, state, state.requester, state.api_url, viewport)
  await openRoom(requester, state.room_id)
  const wait = roomRegion(requester.page).locator(privateWait)
  await wait.locator('[data-room-action="inline-room-decision"]').click()
  await expect(wait.getByText('받는 에이전트 · ' + state.approval.peer.targetName, { exact: true })).toBeVisible()
  await expect(wait.getByText(state.approval.peer.question, { exact: true })).toBeVisible()
  const path = '/api/approvals/' + state.approval.approvalId + '/decision'
  const [response] = await Promise.all([
    requester.page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === path),
    wait.locator('[data-room-action="inline-room-approve"]').click(),
  ])
  assert.equal(response.status(), 200)
  assert.equal((await response.json()).status, 'approved')
} finally {
  await browser.close()
}
