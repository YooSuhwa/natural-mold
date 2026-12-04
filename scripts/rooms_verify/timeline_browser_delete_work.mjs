import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { browserFailureSite, browserSession, openRoom, roomRow } from './timeline_browser_session.mjs'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = frontend('@playwright/test')
const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
for (const url of [state.api_url, state.second_api_url, state.app_url]) {
  assert.equal(new URL(url).hostname, '127.0.0.1')
}
assert.notEqual(state.api_url, state.second_api_url)
assert.notEqual(state.requester.id, state.manager.id)
assert.notEqual(state.assignment_id, state.other_assignment_id)

const timing = { timeout: 60_000 }
const room = '/api/rooms/' + state.room_id
const endpoint = room + '/commands'
const prompt = '[data-room-delete-work]'
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i

function commandPayload(request) {
  if (request.method() !== 'POST' || new URL(request.url()).pathname !== endpoint) return null
  return request.postDataJSON().forwardedProps.moldy
}

async function acknowledgement(response, command) {
  assert.equal(response.status(), 200)
  const frames = (await response.text()).split(/\r?\n/).filter((line) => line.startsWith('data:'))
    .map((line) => JSON.parse(line.slice(5)))
  assert.deepEqual(frames.map((frame) => frame.type), ['RUN_STARTED', 'CUSTOM', 'RUN_FINISHED'])
  assert.equal(frames[0].threadId, state.room_id)
  assert.equal(frames[0].runId, frames[2].runId)
  assert.equal(frames[1].name, 'moldy.command_receipt')
  const receipt = frames[1].value
  assert.equal(receipt.operation, command.operation)
  assert.equal(receipt.clientRequestId, command.clientRequestId)
  assert.equal(receipt.status, 'accepted')
  assert.ok(uuid.test(receipt.receiptId))
  return receipt
}

async function snapshot(viewer) {
  const response = await viewer.context.request.get(viewer.base + room + '/snapshot')
  assert.equal(response.status(), 200)
  return response.json()
}

async function activeTargets(viewer, primaryStatus, sourceState) {
  const view = await snapshot(viewer)
  const source = view.messages.find((message) => message.id === state.message_id)
  assert.equal(source?.state, sourceState)
  const targets = [state.assignment_id, state.other_assignment_id].map((id) =>
    view.assignments.find((attempt) => attempt.id === id))
  assert.ok(targets.every((attempt) => attempt.messageId === state.message_id))
  assert.deepEqual(targets.map((attempt) => attempt.status), [primaryStatus, 'waiting'])
  if (primaryStatus === 'waiting') assert.ok(targets.every((attempt) => attempt.canCancel))
  if (sourceState === 'deleted') {
    assert.equal(Object.hasOwn(source, 'body'), false)
    assert.equal(source.author.kind, 'anonymous')
  }
}

const browser = await chromium.launch()
const viewers = []
const requests = []
const discarded = Promise.withResolvers()
let firstAck = null
let interceptionFailed = false
let phase = 'sign_in'
try {
  const author = await browserSession(browser, state, state.requester, state.api_url, { width: 1280, height: 900 })
  viewers.push(author)
  const peer = await browserSession(browser, state, state.manager, state.second_api_url, { width: 390, height: 844 })
  viewers.push(peer)
  for (const viewer of viewers) {
    viewer.page.on('request', (request) => {
      const data = commandPayload(request)
      if (data) requests.push({ viewer, data })
    })
  }
  await Promise.all(viewers.map((viewer) => openRoom(viewer, state.room_id)))
  const mine = roomRow(author.page, state.message_id)
  const theirs = roomRow(peer.page, state.message_id)
  phase = 'original_active_assignments'
  await activeTargets(author, 'waiting', 'posted')
  await expect(mine).toHaveAttribute('data-moldy-author-id', state.requester.id, timing)
  await expect(theirs.locator('[data-room-action="delete"]')).toHaveCount(0)
  const expectedVersion = Number(await mine.getAttribute('data-moldy-message-version'))
  assert.ok(Number.isSafeInteger(expectedVersion) && expectedVersion > 0)
  await expect(author.page.locator(prompt)).toHaveCount(0)

  phase = 'lose_real_committed_acknowledgement'
  let intercepted = false
  await author.page.route(state.api_url + endpoint, async (route) => {
    const command = commandPayload(route.request())
    if (intercepted || command?.operation !== 'room_delete') return route.fallback()
    intercepted = true
    try {
      // Commit at the real API. The originating tab never receives these response bytes.
      const upstream = await route.fetch({ maxRetries: 0 })
      firstAck = await acknowledgement(upstream, command)
      await discarded.promise
    } catch {
      interceptionFailed = true
    } finally {
      await route.abort('connectionreset').catch(() => {})
    }
  })
  await mine.locator('[data-room-action="delete"]').click()
  await mine.locator('[data-room-action="confirm-delete"]').click()
  await expect.poll(() => Boolean(firstAck || interceptionFailed), timing).toBe(true)
  assert.equal(interceptionFailed, false)
  assert.equal(firstAck.messageId, state.message_id)
  assert.equal(firstAck.messageVersion, expectedVersion + 1)
  await expect(theirs).toHaveAttribute('data-moldy-message-state', 'deleted', timing)
  await expect(mine).toHaveAttribute('data-moldy-message-state', 'deleted', timing)
  for (const viewer of viewers) await expect(viewer.page.locator(prompt)).toHaveCount(0)
  await activeTargets(author, 'waiting', 'deleted')
  assert.deepEqual(requests.map(({ data }) => data.operation), ['room_delete'])
  phase = 'recover_same_receipt_after_tombstone'
  const retry = author.page.waitForResponse((r) => commandPayload(r.request())?.operation === 'room_delete', timing)
  discarded.resolve()
  const replay = await retry
  const second = commandPayload(replay.request())
  assert.equal(second.messageId, state.message_id)
  assert.equal(second.expectedVersion, expectedVersion)
  const secondAck = await acknowledgement(replay, second)
  assert.deepEqual(secondAck, firstAck)
  assert.deepEqual(requests.map(({ data }) => data), [second, second])
  const dialog = author.page.locator(prompt)
  await expect(dialog).toBeVisible(timing)
  const stopFor = (id) => dialog.locator('[data-room-delete-work-assignment="' + id + '"] [data-room-action="stop-deleted-work"]')
  await expect(stopFor(state.assignment_id)).toBeVisible(timing)
  await expect(stopFor(state.other_assignment_id)).toBeVisible(timing)
  await expect(dialog.locator('[data-room-action="keep-deleted-work"]')).toBeVisible(timing)
  await expect(peer.page.locator(prompt)).toHaveCount(0)
  await activeTargets(author, 'waiting', 'deleted')
  phase = 'explicitly_stop_one_attempt'
  const [stop] = await Promise.all([
    author.page.waitForResponse((r) => commandPayload(r.request())?.operation === 'room_cancel', timing),
    stopFor(state.assignment_id).click(),
  ])
  const cancel = commandPayload(stop.request())
  const stopAck = await acknowledgement(stop, cancel)
  assert.equal(cancel.assignmentId, state.assignment_id)
  assert.notEqual(cancel.clientRequestId, second.clientRequestId)
  assert.equal(stopAck.assignmentId, state.assignment_id)
  assert.ok(['stopping', 'applied'].includes(stopAck.workStatus))
  await expect(async () => activeTargets(author, 'canceled', 'deleted')).toPass(timing)
  phase = 'keep_remaining_work'
  await expect(stopFor(state.other_assignment_id)).toBeVisible(timing)
  await dialog.locator('[data-room-action="keep-deleted-work"]').click()
  await expect(dialog).toHaveCount(0, timing)
  await activeTargets(author, 'canceled', 'deleted')
  await expect(theirs).toHaveAttribute('data-moldy-message-state', 'deleted', timing)
  await expect(peer.page.locator(prompt)).toHaveCount(0)
  assert.deepEqual(requests.map(({ data }) => data.operation), ['room_delete', 'room_delete', 'room_cancel'])
  assert.ok(requests.every(({ viewer }) => viewer === author))
  await expect.poll(() => author.wire.report().completedCommands, timing).toBe(2)
  assert.ok(viewers.every((v) => v.wire.report().startedObservations > 0 && !v.browserErrors.length))
  await writeFile(state.exchange, JSON.stringify({
    delete_command: second.clientRequestId, delete_receipt: secondAck.receiptId,
    cancel_command: cancel.clientRequestId, cancel_receipt: stopAck.receiptId,
    delete_attempts: 2, visible_prompts: 1, manager_prompts: 0, cancel_attempts: 1,
    upstream_deletes: 2, verified_deletes: 1, explicit_cancels: 1, remain_active: 1, peer_prompts: 0,
    observations: viewers.reduce((count, v) => count + v.wire.report().startedObservations, 0),
  }), { mode: 0o600 })
} catch (error) {
  const statuses = viewers.map((viewer) => viewer.roomResponses.slice(-6).map((r) => r.status))
  const writes = requests.reduce((count, { data }) => count + Number(data.operation === 'room_delete'), 0)
  throw new Error('R19 two-browser verification failed: ' + JSON.stringify({
    phase, site: browserFailureSite(error), committedDelete: Boolean(firstAck), interceptionFailed, deletesSent: writes,
    cancelsSent: requests.filter(({ data }) => data.operation === 'room_cancel').length,
    recentHttpStatuses: statuses,
  }))
} finally {
  discarded.resolve()
  try { await Promise.all(viewers.map((v) => v.wire.close())) }
  finally { await browser.close() }
}
