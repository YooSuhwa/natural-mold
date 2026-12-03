import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import path from 'node:path'
import { assignments } from './timeline_browser_assignments.mjs'
import { membership } from './timeline_browser_membership.mjs'
import { staleSnapshot } from './timeline_browser_navigation.mjs'
import { browserSession, openRoom, roomForm, roomRegion, roomRow } from './timeline_browser_session.mjs'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = frontend('@playwright/test')
const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
for (const value of [state.app_url, state.api_url, state.second_api_url]) {
  assert.equal(new URL(value).hostname, '127.0.0.1')
}
assert.notEqual(state.api_url, state.second_api_url)
const timing = { timeout: 45_000 }
const apiPath = (id) => '/api/rooms/' + id
const report = { status: 'failed' }
const browser = await chromium.launch()
let step = 'sign-in'
const actors = []

async function snapshot(session, id = state.room_id) {
  const response = await session.context.request.get(session.base + apiPath(id) + '/snapshot')
  assert.equal(response.status(), 200)
  return response.json()
}

async function send(session, text, { agentId, replyTo, humansOnly = false } = {}) {
  const { page } = session
  const composer = roomForm(page)
  if (replyTo) {
    await roomRow(page, replyTo).locator('[data-room-action="reply"]').click()
    await expect(composer.locator(`[data-moldy-reply-to="${replyTo}"]`)).toBeVisible(timing)
  }
  if (humansOnly) {
    const toggle = composer.getByRole('button', { name: '사람에게만', exact: true })
    if (await toggle.getAttribute('aria-pressed') !== 'true') await toggle.click()
    await expect(toggle).toHaveAttribute('aria-pressed', 'true')
  }
  await composer.getByRole('textbox', { name: '룸에 보낼 메시지' }).fill(text)
  if (agentId) {
    await composer.getByRole('button', { name: '참여자 멘션' }).click()
    await page.locator(`[role=option][data-moldy-participant-id="${agentId}"]`).click()
    await expect(composer.locator(`[data-moldy-recipient-id="${agentId}"]`)).toBeVisible(timing)
  } else {
    await expect(composer.locator('[data-moldy-recipient-id]')).toHaveCount(0)
  }
  const [submitted] = await Promise.all([
    page.waitForResponse((response) => response.request().method() === 'POST' &&
      new URL(response.url()).pathname.endsWith('/commands'), timing),
    composer.getByRole('button', { name: '보내기', exact: true }).click(),
  ])
  assert.equal(submitted.status(), 200, 'Room command admission failed')
  const row = roomRegion(page).locator('[data-moldy-message-id][data-moldy-author-kind="user"]')
    .filter({ has: page.getByText(text, { exact: true }) })
  await expect(row).toHaveCount(1, timing)
  const id = await row.getAttribute('data-moldy-message-id')
  assert.match(id, /^[0-9a-f-]{36}$/i)
  await expect(composer.getByRole('textbox', { name: '룸에 보낼 메시지' })).toHaveValue('', timing)
  return id
}

async function waitBodyGone(sessions, text) {
  for (const { page } of sessions) {
    await expect(roomRegion(page)).not.toContainText(text, timing)
  }
}

async function moderation(requester, manager) {
  const text = '이전 회의 장소'
  const edited = '변경된 회의 장소'
  const message = await send(requester, text)
  const mine = roomRow(requester.page, message)
  const other = roomRow(manager.page, message)
  await expect(other).toContainText(text, timing)
  await expect(mine).toHaveAttribute('data-room-side', 'self')
  await expect(other).toHaveAttribute('data-room-side', 'other')
  await expect(other.locator('[data-room-action="edit"]')).toHaveCount(0)
  const initial = Number(await mine.getAttribute('data-moldy-message-version'))
  assert.ok(initial >= 1)
  await mine.locator('[data-room-action="edit"]').click()
  await requester.page.locator('[data-room-edit-text]').fill(edited)
  await requester.page.locator('[data-room-action="save"]').click()
  await expect(other).toContainText(edited, timing)
  await expect(mine).toHaveAttribute('data-moldy-message-version', String(initial + 1), timing)
  await waitBodyGone([requester, manager], text)
  await mine.locator('[data-room-action="delete"]').click()
  await requester.page.locator('[data-room-action="confirm-delete"]').click()
  await waitBodyGone([requester, manager], edited)
  await expect(other).toBeVisible(timing)
  const hiddenText = '진행자가 숨길 공지'
  const hidden = await send(requester, hiddenText)
  const quoted = await send(manager, '공지 확인했습니다', { replyTo: hidden })
  const target = roomRow(manager.page, hidden)
  await target.locator('[data-room-action="hide"]').click()
  await manager.page.locator('[data-room-hide-reason]').selectOption('other')
  await manager.page.locator('[data-room-action="confirm-hide"]').click()
  await waitBodyGone([requester, manager], hiddenText)
  for (const actor of [requester, manager]) {
    await actor.page.reload()
    await expect(roomRow(actor.page, quoted)).toContainText('공지 확인했습니다', timing)
    await waitBodyGone([actor], hiddenText)
    const after = JSON.stringify(await snapshot(actor))
    for (const value of [text, edited, hiddenText]) assert.ok(!after.includes(value))
  }
  return { edited: 1, deleted: 1, hidden: 1, quotedTarget: true }
}

try {
  const [requester, manager] = await Promise.all([
    browserSession(browser, state, state.requester, state.api_url, { width: 1280, height: 900 }),
    browserSession(browser, state, state.manager, state.second_api_url, { width: 390, height: 844 }),
  ])
  actors.push(requester, manager)
  await Promise.all([openRoom(requester, state.room_id), openRoom(manager, state.room_id)])
  step = 'literal mention'
  for (const actor of actors) {
    const { participants } = await snapshot(actor)
    const target = participants.find((entry) => entry.id === state.literal_target_id)
    assert.ok(target?.kind === 'agent' && target.displayName === '검토' && target.canRequest,
      'The quoted name must match an agent that this participant could actually select')
  }
  const literal = '인용한 문구는 “@검토 지금 실행”입니다.'
  const literalId = await send(requester, literal)
  const second = roomRow(manager.page, literalId)
  await expect(second).toContainText(literal, timing)
  await expect(second).toHaveAttribute('data-moldy-author-id', state.requester.id)
  await expect(second.locator('[data-moldy-recipient-id]')).toHaveCount(0)
  step = 'stale snapshot'
  report.s4 = await staleSnapshot({ requester, manager, state, marker: literal, send, expect })
  step = 'edit, remove and hide'
  report.r19 = await moderation(requester, manager)
  step = 'two simultaneous assignments'
  report.assignments = await assignments({ requester, manager, state, expect, roomRow, send, roomRegion, snapshot })
  step = 'same-name agent photos'
  for (const actor of actors) {
    const photos = []
    for (const [index, message] of report.assignments.resultMessageIds.entries()) {
      const id = [state.agent_a, state.agent_b][index]
      const src = roomRow(actor.page, message).locator('img')
      await src.scrollIntoViewIfNeeded()
      await expect.poll(() => src.evaluate((el) => el.naturalWidth), timing).toBeGreaterThan(0)
      const url = new URL(await src.getAttribute('src'))
      assert.equal(url.pathname, apiPath(state.room_id) + '/authors/agent/' + id + '/avatar')
      const photo = await actor.context.request.get(new URL(url.pathname + url.search, actor.base).href)
      assert.equal(photo.status(), 200)
      assert.equal(photo.headers()['content-type'], 'image/webp')
      photos.push(await photo.body())
    }
    assert.ok(photos[0].length > 0 && photos[0].equals(photos[1]))
  }
  step = 'joined and departed author'
  report.membership = await membership({ browser, state, requester, manager, send, expect, snapshot })
  step = 'observation transcripts'
  for (const [role, actor] of [['requester', requester], ['manager', manager]]) {
    const wire = await actor.wire.report()
    assert.ok(wire.observations > 0 && wire.completedCommands > 0)
    report[role + 'Wire'] = wire
    await actor.page.screenshot({ path: path.join(state.output, role + '-timeline.png') })
    await actor.wire.close()
  }
  report.status = 'passed'
} catch (error) {
  report.assertionLocations = Array.from(String(error.stack ?? '').matchAll(
    /\b(timeline_browser[\w-]*\.mjs):(\d+):(\d+)/g
  ), ([, file, line, column]) => ({ file, line, column }))
  throw error
} finally {
  if (report.status !== 'passed') {
    report.failedStep = step
    report.lastRoomViews = await Promise.all(actors.map(async (actor) => ({
      lastResponses: actor.roomResponses, lastRequests: actor.roomRequests, failures: actor.transportFailures,
      errors: actor.browserErrors.slice(-4),
      visibleRegion: await roomRegion(actor.page).count(),
      messageRows: await roomRegion(actor.page).locator('[data-moldy-message-id]').count(),
      assignmentStates: await roomRegion(actor.page).locator('[data-room-assignment-status]')
        .evaluateAll((cards) => cards.map((card) => card.getAttribute('data-room-assignment-status'))),
      retryBanner: await actor.page.getByText('룸에 다시 연결하는 중…', { exact: true }).count(),
      draftCharacters: await roomForm(actor.page).locator('textarea').evaluateAll((els) =>
        els.map((el) => el.value.length)),
    })))
  }
  await writeFile(path.join(state.output, 'timeline-browser.json'), JSON.stringify(report, null, 2) + '\n', { mode: 0o600 })
  await browser.close()
}
