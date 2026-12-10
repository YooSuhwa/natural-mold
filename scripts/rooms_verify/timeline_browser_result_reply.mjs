import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { browserFailureSite, browserSession, openRoom, roomForm, roomRow } from './timeline_browser_session.mjs'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = frontend('@playwright/test')
const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
const ui = { timeout: 45_000 }
const completion = { timeout: 120_000 }
const uuid = /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i
const roomPath = '/api/rooms/' + state.room_id
for (const base of [state.app_url, state.api_url, state.second_api_url]) {
  assert.equal(new URL(base).hostname, '127.0.0.1')
}
assert.notEqual(state.api_url, state.second_api_url)

async function checkOriginal(session, eligible) {
  const response = await session.context.request.get(session.base + roomPath + '/snapshot')
  assert.equal(response.status(), 200)
  const snapshot = await response.json()
  assert.equal(snapshot.roomId, state.room_id)
  assert.equal(snapshot.assignments.length, 1)
  const [original] = snapshot.assignments
  assert.equal(original.id, state.assignment_id)
  assert.equal(original.taskId, state.task_id)
  assert.equal(original.requestId, state.request_id)
  assert.equal(original.messageId, state.message_id)
  assert.equal(original.attemptNo, 1)
  assert.equal(original.status, 'completed')
  assert.equal(original.canFollowup, eligible)
  const result = snapshot.messages.find((message) => message.id === state.result_id)
  assert.equal(result?.author.kind, 'agent')
  assert.equal(result.assignmentId, original.id)
}

async function selectResult(session, humansOnly, route) {
  const { page } = session
  const row = roomRow(page, state.result_id)
  await expect(row).toHaveAttribute('data-room-assignment-id', state.assignment_id, ui)
  await expect(row).toHaveAttribute('data-moldy-author-kind', 'agent', ui)
  await row.locator('[data-room-action="reply"]').click()
  const form = roomForm(page)
  await expect(form.locator('[data-moldy-reply-to="' + state.result_id + '"]')).toBeVisible(ui)
  const toggle = form.getByRole('button', { name: '사람에게만', exact: true })
  if (await toggle.getAttribute('aria-pressed') !== String(humansOnly)) await toggle.click()
  await expect(toggle).toHaveAttribute('aria-pressed', String(humansOnly), ui)
  await expect(form.locator('[data-room-reply-mode="' + route + '"]')).toBeVisible(ui)
  await expect(form.locator('[data-moldy-recipient-id]')).toHaveCount(0)
}

async function submit(session, text, operation) {
  const { page } = session
  const form = roomForm(page)
  await form.getByRole('textbox', { name: '룸에 보낼 메시지' }).fill(text)
  const [response] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' &&
      new URL(r.url()).pathname === roomPath + '/commands', ui),
    form.getByRole('button', { name: '보내기', exact: true }).click(),
  ])
  assert.equal(response.status(), 200)
  const envelope = response.request().postDataJSON()
  const command = envelope.forwardedProps.moldy
  assert.equal(command.operation, operation)
  assert.ok(command.text === text)
  assert.ok(uuid.test(command.clientRequestId))
  assert.equal(envelope.threadId, state.room_id)
  assert.equal(envelope.runId, 'mctl1:' + operation + ':' + command.clientRequestId)
  const frames = (await response.text()).split(/\r?\n/).filter((s) => s.startsWith('data:'))
    .map((s) => JSON.parse(s.slice(5)))
  assert.deepEqual(frames.map((f) => f.type), ['RUN_STARTED', 'CUSTOM', 'RUN_FINISHED'])
  for (const frame of [frames[0], frames[2]]) {
    assert.equal(frame.runId, envelope.runId)
    assert.equal(frame.threadId, envelope.threadId)
  }
  assert.equal(frames[2].outcome?.type, 'success')
  assert.equal(frames[1].name, 'moldy.command_receipt')
  const receipt = frames[1].value
  assert.equal(receipt.operation, operation)
  assert.equal(receipt.clientRequestId, command.clientRequestId)
  assert.equal(receipt.status, 'accepted')
  assert.ok(uuid.test(receipt.receiptId))
  assert.ok(!JSON.stringify(receipt).includes(text))
  await expect(form.locator('[data-moldy-reply-to]')).toHaveCount(0, ui)
  return { command, receipt }
}

async function record(session, reader, text, humansOnly) {
  await selectResult(session, humansOnly, 'post')
  const { command, receipt } = await submit(session, text, 'room_post')
  assert.equal(command.replyToMessageId, state.result_id)
  assert.equal(command.audience, humansOnly ? 'humans' : 'room')
  assert.deepEqual(command.recipientIds ?? [], [])
  assert.ok(uuid.test(receipt.messageId))
  assert.equal(receipt.messageVersion, 1)
  for (const field of ['requestId', 'taskId', 'assignmentIds', 'assignmentId', 'workStatus']) {
    assert.equal(receipt[field], undefined)
  }
  for (const { page } of [session, reader]) {
    const row = roomRow(page, receipt.messageId)
    await expect(row).toHaveAttribute('data-moldy-author-kind', 'user', ui)
    await expect(row).toHaveAttribute('data-moldy-author-id', session.account.id, ui)
    await expect(row.getByText(text, { exact: true })).toBeVisible(ui)
    await expect(row.locator('[data-room-reply-to="' + state.result_id + '"]')).toBeVisible(ui)
    await expect(row.locator('[data-room-request-id]')).toHaveCount(0, ui)
  }
  return {
    operation: command.operation, receipt: receipt.receiptId,
    command: command.clientRequestId, message: receipt.messageId,
  }
}

const sessions = []
const browser = await chromium.launch()
let phase = 'sign_in'
try {
  const viewport = { width: 1280, height: 900 }
  const requester = await browserSession(browser, state, state.requester, state.api_url, viewport)
  sessions.push(requester)
  const peer = await browserSession(browser, state, state.peer, state.second_api_url, viewport)
  sessions.push(peer)
  phase = 'public_result'
  await Promise.all(sessions.map((session) => openRoom(session, state.room_id)))
  await Promise.all([checkOriginal(peer, false), checkOriginal(requester, true)])
  phase = 'peer_result_reply'
  const peerPost = await record(peer, requester, state.peer_text, false)
  await checkOriginal(requester, true)
  phase = 'requester_people_only'
  const humanPost = await record(requester, peer, state.human_text, true)
  await checkOriginal(requester, true)
  phase = 'requester_result_followup'
  await selectResult(requester, false, 'followup')
  const { command, receipt } = await submit(requester, state.instruction, 'room_followup')
  assert.equal(command.assignmentId, state.assignment_id)
  assert.deepEqual(Object.keys(command).sort(), ['assignmentId', 'clientRequestId', 'operation', 'text'])
  assert.equal(receipt.workStatus, 'applied')
  assert.equal(receipt.taskId, state.task_id)
  assert.equal(receipt.requestId, state.request_id)
  assert.ok(uuid.test(receipt.assignmentId) && receipt.assignmentId !== state.assignment_id)
  const ack = roomForm(requester.page).locator('[data-room-followup-client-request-id="' + command.clientRequestId + '"]')
  await expect(ack).toBeVisible(ui)
  await expect(ack).toHaveAttribute('data-room-followup-status', 'applied', ui)
  await expect(ack).toHaveAttribute('data-room-followup-assignment-id', state.assignment_id, ui)
  phase = 'completed_successor'
  const successor = roomRow(requester.page, state.message_id)
    .locator('article[data-room-assignment-id="' + receipt.assignmentId + '"]')
  await expect(successor).toHaveAttribute('data-room-assignment-status', 'completed', completion)
  await requester.page.reload({ waitUntil: 'domcontentloaded' })
  await expect(successor).toHaveAttribute('data-room-assignment-status', 'completed', ui)
  phase = 'wire_reconciliation'
  const commands = [2, 1]
  const minObservations = [2, 1]
  let observations = 0
  for (const [i, session] of sessions.entries()) {
    await expect.poll(() => session.wire.report().observations, ui).toBeGreaterThanOrEqual(minObservations[i])
    const wire = session.wire.report()
    assert.equal(wire.commands, commands[i])
    assert.equal(wire.completedCommands, commands[i])
    assert.equal(session.browserErrors.length, 0)
    observations += wire.observations
  }
  const posts = [peerPost, humanPost]
  assert.equal(new Set([command.clientRequestId, ...posts.map((p) => p.command)]).size, 3)
  assert.equal(new Set([receipt.receiptId, ...posts.map((p) => p.receipt)]).size, 3)
  await writeFile(state.exchange, JSON.stringify({
    posts, followup: { receipt: receipt.receiptId, command: command.clientRequestId, successor: receipt.assignmentId },
    observations, commands: commands.reduce((count, n) => count + n, 0),
  }), { mode: 0o600 })
} catch (error) {
  if (state.evidence) {
    await writeFile(state.evidence, JSON.stringify({ status: 'failed', phase, site: browserFailureSite(error) }) + '\n', { mode: 0o600 })
  }
  throw new Error('R13 contextual result reply failed during ' + phase)
} finally {
  try {
    await Promise.all(sessions.map(({ wire }) => wire.close()))
  } finally {
    await browser.close()
  }
}
