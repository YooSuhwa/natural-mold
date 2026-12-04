import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { browserSession, openRoom, roomRow } from './timeline_browser_session.mjs'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = frontend('@playwright/test')
const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
const timing = { timeout: 60_000 }
const uuid = /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i
for (const base of [state.app_url, state.api_url, state.second_api_url]) {
  assert.equal(new URL(base).hostname, '127.0.0.1')
}
const browser = await chromium.launch()
let phase = 'sign_in'
let session
try {
  session = await browserSession(browser, state, state.requester, state.api_url, { width: 1280, height: 900 })
  const { page } = session
  phase = 'original_attempt'
  await openRoom(session, state.room_id)
  const row = roomRow(page, state.message_id)
  const attempt = (id) => row.locator(`article[data-room-assignment-id="${id}"]`)
  const completed = attempt(state.assignment_id)
  await expect(completed).toHaveAttribute('data-room-assignment-status', 'completed', timing)
  phase = 'open_followup'
  await completed.locator('[data-room-action="followup-assignment"]').click()
  await completed.locator('[data-room-followup-text]').fill(state.instruction)
  phase = 'submit_followup'
  const route = `/api/rooms/${state.room_id}/commands`
  const [response] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname === route, timing),
    completed.locator('[data-room-action="send-followup"]').click(),
  ])
  assert.equal(response.status(), 200)
  const command = response.request().postDataJSON().forwardedProps.moldy
  assert.equal(command.operation, 'room_followup')
  assert.equal(command.assignmentId, state.assignment_id)
  assert.ok(command.text === state.instruction && uuid.test(command.clientRequestId))
  phase = 'acknowledgement'
  const frames = (await response.text()).split(/\r?\n/).filter((s) => s.startsWith('data:')).map((s) => JSON.parse(s.slice(5)))
  assert.deepEqual(frames.map((f) => f.type), ['RUN_STARTED', 'CUSTOM', 'RUN_FINISHED'])
  assert.equal(frames[1].name, 'moldy.command_receipt')
  const receipt = frames[1].value
  assert.equal(receipt.operation, command.operation)
  assert.equal(receipt.clientRequestId, command.clientRequestId)
  assert.equal(receipt.status, 'accepted')
  assert.equal(receipt.workStatus, 'applied')
  assert.equal(receipt.requestId, state.request_id)
  assert.equal(receipt.taskId, state.task_id)
  assert.ok(uuid.test(receipt.receiptId) && uuid.test(receipt.assignmentId) && receipt.assignmentId !== state.assignment_id)
  assert.ok(!JSON.stringify(receipt).includes(state.instruction))
  await expect(row.locator(`[data-room-followup-status="applied"][data-room-followup-client-request-id="${command.clientRequestId}"]`)).toBeVisible(timing)
  phase = 'successor_completion'
  const successor = attempt(receipt.assignmentId)
  await expect(successor).toHaveAttribute('data-room-assignment-status', 'completed', timing)
  await page.reload()
  await expect(successor).toHaveAttribute('data-room-assignment-status', 'completed', timing)
  await expect(row).toHaveCount(1, timing)
  await expect.poll(() => session.wire.report().observations, timing).toBeGreaterThanOrEqual(2)
  const wire = session.wire.report()
  assert.equal(wire.commands, 1)
  assert.equal(wire.completedCommands, 1)
  assert.ok(wire.observations >= 2)
  assert.equal(session.browserErrors.length, 0)
  await writeFile(state.exchange, JSON.stringify({
    receipt: receipt.receiptId, command: command.clientRequestId, successor: receipt.assignmentId,
    commands: wire.completedCommands, observations: wire.observations,
  }), { mode: 0o600 })
} catch {
  await writeFile(state.evidence, JSON.stringify({ status: 'failed', phase }) + '\n', { mode: 0o600 })
  throw new Error(`R13 browser follow-up failed during ${phase}`)
} finally {
  try {
    if (session) await session.wire.close()
  } finally {
    await browser.close()
  }
}
