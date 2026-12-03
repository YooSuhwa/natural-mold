import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { openRoom, roomRegion, roomRow } from './timeline_browser_session.mjs'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { expect } = frontend('@playwright/test')
const timing = { timeout: 45_000 }

async function timelineSnapshot(session, roomId) {
  const path = '/api/rooms/' + roomId + '/snapshot'
  const [response] = await Promise.all([
    session.page.waitForResponse((response) => response.request().method() === 'GET' &&
      new URL(response.url()).pathname === path, timing),
    openRoom(session, roomId),
  ])
  assert.equal(response.status(), 200)
  return response.json()
}

function privateDataAbsent(value, ids) {
  const normalized = JSON.stringify(value).toLowerCase().replaceAll('-', '')
  assert.ok(ids.every((id) => !normalized.includes(id.toLowerCase().replaceAll('-', ''))),
    'Private execution or approval identity appeared on a public room surface')
}

export async function verifyInlineApproval(state, { requester, manager, outsider }, mark = () => {}) {
  const { room_id: roomId, assignment_id: assignmentId, approval_id: approvalId,
    message_id: messageId, private_ids: privateIds } = state.inline
  assert.notEqual(approvalId, state.approval_id)
  assert.notEqual(assignmentId, state.assignment_id)
  const roomPath = '/api/rooms/' + roomId
  const detail = roomPath + '/assignments/' + assignmentId
  const decisionPath = '/api/approvals/' + approvalId + '/decision'
  const decision = { decisions: [{ type: 'reject' }] }
  mark('room_snapshots')
  const [own, other, outside] = await Promise.all([
    timelineSnapshot(requester, roomId),
    timelineSnapshot(manager, roomId),
    outsider.context.request.get(outsider.base + roomPath + '/snapshot'),
  ])
  assert.equal(outside.status(), 404)
  mark('summary_visibility')
  const pending = own.items.find((item) => item.id === approvalId)
  assert.ok(pending && pending.kind === 'wait' && pending.status === 'pending' &&
    pending.assignmentId === assignmentId && pending.canDecide === true)
  assert.equal(pending.approval ?? null, null)
  privateDataAbsent(own, privateIds)
  privateDataAbsent(other, [approvalId, ...privateIds])
  const peer = roomRegion(manager.page)
  await expect(roomRow(manager.page, messageId)).toBeVisible(timing)
  await expect(peer.locator('[data-room-action="inline-room-decision"]')).toHaveCount(0, timing)
  await expect(peer.getByText('현재 시각 확인', { exact: true })).toHaveCount(0, timing)
  privateDataAbsent(await peer.evaluate((node) => node.outerHTML), [approvalId, ...privateIds])
  const coarse = other.assignments.find((assignment) => assignment.id === assignmentId)
  if (coarse) {
    assert.equal(coarse.detailAllowed, false)
    await expect(peer.locator(`[data-room-assignment-id="${assignmentId}"]`)).toBeVisible(timing)
  }
  mark('peer_denials')
  for (const actor of [manager, outsider]) {
    const denied = await actor.context.request.post(actor.base + decisionPath, {
      headers: actor.headers, data: decision,
    })
    assert.equal(denied.status(), 404)
  }

  const page = requester.page
  const message = roomRow(page, messageId)
  const wait = message.locator(`[data-room-wait-id="${approvalId}"]`)
  const attempts = []
  const requests = (request) => attempts.push([request.method(), new URL(request.url()).pathname])
  page.on('request', requests)
  try {
    mark('open_review')
    const [loaded] = await Promise.all([
      page.waitForResponse((response) => response.request().method() === 'GET' &&
        new URL(response.url()).pathname === detail + '/snapshot', timing),
      wait.locator('[data-room-action="inline-room-decision"]').click(),
    ])
    assert.equal(loaded.status(), 200)
    const selected = await loaded.json()
    assert.equal(selected.assignmentId, assignmentId)
    const item = selected.items.find((candidate) => candidate.id === approvalId)
    assert.deepEqual(item?.approval, {
      approvalId, tool: 'current_datetime', decisions: ['approve', 'reject'],
    })
    privateDataAbsent(selected, privateIds)
    mark('review_controls')
    await expect(wait.getByText('현재 시각 확인', { exact: true })).toBeVisible(timing)
    await expect(wait.locator('[data-room-action="inline-room-approve"]')).toBeVisible(timing)
    await expect(page.getByRole('dialog')).toHaveCount(0, timing)
    mark('reject_click')
    const [response] = await Promise.all([
      page.waitForResponse((r) => r.request().method() === 'POST' &&
        new URL(r.url()).pathname === decisionPath, timing),
      wait.locator('[data-room-action="inline-room-reject"]').click(),
    ])
    mark('decision_receipt')
    assert.equal(response.status(), 200)
    assert.deepEqual(response.request().postDataJSON(), decision)
    const rejected = await response.json()
    assert.equal(rejected.id, approvalId)
    assert.equal(rejected.source, 'room')
    assert.equal(rejected.room_id, roomId)
    assert.equal(rejected.assignment_id, assignmentId)
    assert.equal(rejected.status, 'rejected')
    privateDataAbsent(rejected, privateIds)
    mark('terminal_controls')
    await expect(wait.locator('[data-room-action="inline-room-reject"]')).toHaveCount(0, timing)
    const destination = new URL(page.url())
    assert.equal(destination.pathname, '/projects/' + roomId)
    assert.equal(destination.search, '')
    assert.equal(attempts.filter(([method, path]) => method === 'POST' && path === decisionPath).length, 1)
    assert.equal(attempts.filter(([method, path]) => method === 'GET' && path === detail + '/ag-ui').length, 0)
    // The global sidebar may refresh its own conversation directory. Room controls
    // must never open the assignment's private conversation, run or interrupt.
    privateDataAbsent(attempts, privateIds)
    return {
      inline_rejected_browser_posts: 1, inline_verified_clock_cards: 1,
      inline_other_member_decision_controls: 0, inline_denied_decisions: 2,
      inline_outsider_room_denials: 1, inline_detail_subscriptions: 0,
    }
  } finally {
    page.off('request', requests)
  }
}
