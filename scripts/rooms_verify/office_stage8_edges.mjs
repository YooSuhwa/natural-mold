import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, enterOffice, expect, loginOfficeContext, openOfficeDrawer } from './office_live_session.mjs'

const [origin, fixtureFile, output, mode] = process.argv.slice(2)
assert.equal(new URL(origin).hostname, '127.0.0.1')
assert.ok(['retry', 'decisions', 'staff'].includes(mode))
const fixture = JSON.parse(await readFile(fixtureFile, 'utf8'))
fixture.app_url = origin
const room = fixture.room_id
const prefix = `/api/rooms/${room}`
const wait = { timeout: 60_000 }
const result = {}
await mkdir(output, { recursive: true })
const browser = await chromium.launch({
  channel: 'chromium',
  args: process.platform === 'darwin' ? ['--use-gl=angle', '--use-angle=metal'] : [],
})

async function write(context, method, path, data, headers = {}) {
  const csrf = (await context.cookies()).find(({ name }) => name === 'moldy_csrf')
  assert.ok(csrf)
  return context.request.fetch(path, { method, data, headers: { 'X-CSRF-Token': csrf.value, ...headers } })
}

async function command(context, target, operation, fields, key = randomUUID()) {
  const response = await write(context, 'POST', `/api/rooms/${target}/commands`, {
    protocolVersion: '1.0', threadId: target, runId: `mctl1:${operation}:${key}`,
    messages: [], tools: [], context: [], state: {},
    forwardedProps: { moldy: { operation, clientRequestId: key, ...fields } },
  }, { Accept: 'text/event-stream' })
  assert.equal(response.status(), 200, operation)
  const frames = (await response.text()).split('\n').filter((row) => row.startsWith('data:'))
  const receipt = frames.map((row) => JSON.parse(row.slice(5)))
    .find((event) => event.name === 'moldy.command_receipt')?.value
  assert.equal(receipt?.status, 'accepted', operation)
  return receipt
}

const roster = (page, id) => page.locator(`[data-office-roster-id="${id}"]`)
const card = (page) => page.locator('[data-office-panel="person"]')
const recordPath = (assignment, attempt) => `${prefix}/assignments/${assignment}/office-record?attempt_no=${attempt}`
const shot = (page, name) => page.screenshot({ path: join(output, name + '.png') })

async function currentRecord(context, id, attempt, statuses) {
  let run
  await expect.poll(async () => {
    const response = await context.request.get(recordPath(id, attempt))
    if (!response.ok()) return response.status()
    const record = await response.json()
    assert.equal(record.assignment_id, id)
    assert.equal(record.attempt_no, attempt)
    run = record.runs[0]
    return run?.status === 'completed' ? run.plan.map(({ status }) => status) : run?.status
  }, wait).toEqual(statuses)
  return run
}

async function verifyRetry(context) {
  const agent = fixture.free_recipient_agent_id
  const recipients = [{ kind: 'agent', id: agent }]
  const post = { text: `오피스 재실행 검수 ${Date.now()} E2E_RUNTIME_TODO_POLICY`, recipientIds: recipients }
  const requestKey = randomUUID()
  const first = await command(context, room, 'room_post', post, requestKey)
  const [original] = first.assignmentIds
  assert.equal(first.assignmentIds.length, 1)
  assert.deepEqual(await command(context, room, 'room_post', post, requestKey), first)
  const oldRun = await currentRecord(context, original, 1, ['completed', 'pending'])
  const snapshot = await context.request.get(`${prefix}/assignments/${original}/snapshot`)
  assert.equal(snapshot.status(), 200)
  const taskId = (await snapshot.json()).assignments.find(({ id }) => id === original)?.taskId
  assert.ok(taskId)

  const edit = await command(context, room, 'room_edit', {
    messageId: first.messageId, expectedVersion: 1,
    text: `오피스 재실행 개정 검수 ${Date.now()} E2E_LANGGRAPH_V3`,
  })
  assert.equal(edit.messageVersion, 2)
  await command(context, room, 'room_retry', {
    assignmentId: original, messageId: first.messageId, expectedVersion: 2,
  })
  let successor
  await expect.poll(async () => {
    const response = await context.request.get(`${prefix}/agents/${agent}/assignments?current=true&limit=50`)
    if (!response.ok()) return response.status()
    successor = (await response.json()).items.find(({ assignment }) =>
      assignment.taskId === taskId && assignment.attemptNo === 2)
    return !!successor
  }, wait).toBe(true)
  const retry = successor.assignment.id
  const newRun = await currentRecord(context, retry, 2, ['completed', 'in_progress', 'pending'])
  assert.notEqual(oldRun.id, newRun.id)
  assert.equal((await context.request.get(recordPath(original, 2))).status(), 404)
  assert.equal((await context.request.get(recordPath(retry, 1))).status(), 404)
  assert.equal((await currentRecord(context, original, 1, ['completed', 'pending'])).id, oldRun.id)

  const page = await context.newPage()
  await enterOffice(page, room, origin)
  await openOfficeDrawer(page, 'roster')
  await roster(page, agent).click(wait)
  await card(page).getByRole('tab', { name: '일지', exact: true }).click(wait)
  const select = card(page).getByLabel('업무 고르기')
  for (const [assignment, attempt] of [[original, 1], [retry, 2], [original, 1]]) {
    if ((await select.inputValue()) === assignment) {
      const other = assignment === original ? retry : original
      await select.selectOption(other, wait)
    }
    const proof = page.waitForResponse((response) => {
      const url = new URL(response.url())
      return url.pathname + url.search === recordPath(assignment, attempt) && response.ok()
    }, wait)
    await select.selectOption(assignment, wait)
    await expect(select.locator('option:checked')).toHaveText(new RegExp(`^배정 ${attempt}회차`), wait)
    assert.equal((await (await proof).json()).runs[0].id, attempt === 1 ? oldRun.id : newRun.id)
    const trace = card(page).getByText('트레이스', { exact: true })
    await trace.click(wait)
    await expect(card(page).getByText('개인 계획 기록', { exact: true })).toBeVisible(wait)
    await shot(page, `attempt-${attempt}`)
  }
  result.retryAttempts = [1, 2]
  result.idempotentPost = true
}

async function pendingApproval(context) {
  const agent = fixture.approval_agent_id
  const receipt = await command(context, room, 'room_post', {
    text: `오피스 결재 경합 검수 ${Date.now()} E2E_ROOM_CLOCK_APPROVAL`,
    recipientIds: [{ kind: 'agent', id: agent }],
  })
  const [assignment] = receipt.assignmentIds
  const path = `${prefix}/assignments/${assignment}/snapshot`
  let approval
  await expect.poll(async () => {
    const response = await context.request.get(path)
    if (!response.ok()) return response.status()
    approval = (await response.json()).items.find((item) => item.canDecide && item.approval?.tool === 'current_datetime')
    return !!approval
  }, wait).toBe(true)
  return { agent, assignment, approvalId: approval.approval.approvalId }
}

async function openApproval(page, { agent, assignment }) {
  if (await card(page).count()) await card(page).getByRole('button', { name: '패널 닫기', exact: true }).click(wait)
  await roster(page, agent).click(wait)
  const row = card(page).locator(`[data-office-assignment-id="${assignment}"]`)
  await row.getByRole('button', { name: '응답하기', exact: true }).click(wait)
  const modal = page.locator('[data-office-decision="approval"]')
  await expect(modal.getByRole('button', { name: '승인', exact: true })).toBeEnabled(wait)
  return modal
}

async function verifyDecisions(owner) {
  const requester = await loginOfficeContext(browser, fixture, 'requester')
  const otherSession = await loginOfficeContext(browser, fixture, 'requester')
  const page = await requester.newPage()
  const ready = await pendingApproval(requester)
  await enterOffice(page, room, origin)
  await openOfficeDrawer(page, 'roster')
  let modal = await openApproval(page, ready)
  const path = `/api/approvals/${ready.approvalId}/decision`
  const settled = await write(otherSession, 'POST', path, { decisions: [{ type: 'reject' }] })
  assert.equal(settled.status(), 200)
  assert.equal((await settled.json()).status, 'rejected')
  await otherSession.close()
  const late = await write(requester, 'POST', path, { decisions: [{ type: 'approve' }] })
  assert.ok([404, 409, 410].includes(late.status()), `Unexpected late decision status ${late.status()}`)
  await expect(modal.getByRole('button', { name: '승인', exact: true })).toHaveCount(0, wait)
  result.lateDecision = late.status()

  const next = await pendingApproval(requester)
  if (await modal.count()) await modal.getByRole('button', { name: '패널 닫기', exact: true }).click(wait)
  modal = await openApproval(page, next)
  const ownerGrants = `/api/resources/room/${room}/grants`
  const response = await owner.request.get(ownerGrants)
  assert.equal(response.status(), 200)
  const matches = (await response.json()).items.filter(({ principal }) =>
    principal.type === 'user' && principal.id === fixture.accounts.requester.id)
  assert.equal(matches.length, 1)
  const [grant] = matches
  const revoked = await write(owner, 'DELETE', `/api/grants/${grant.grant_id}`)
  assert.equal(revoked.status(), 204)
  try {
    await expect.poll(async () => (await requester.request.get(`${prefix}/office-roster`)).status(), wait).toBe(404)
    const denied = await write(requester, 'POST', `/api/approvals/${next.approvalId}/decision`, {
      decisions: [{ type: 'approve' }],
    })
    assert.ok([403, 404].includes(denied.status()), `Unexpected revoked decision status ${denied.status()}`)
    await expect(modal).toHaveCount(0, wait)
    await expect(card(page)).toHaveCount(0, wait)
    await expect(roster(page, next.agent)).toHaveCount(0, wait)
    const hidden = await requester.request.get(recordPath(next.assignment, 1))
    assert.equal(hidden.status(), 404)
    await shot(page, 'revoked-office')
    result.revokedDecision = denied.status()
    result.revokedRecord = hidden.status()
  } finally {
    const restore = await write(owner, 'POST', ownerGrants, {
      principal: grant.principal, level: grant.level,
      expires_at: grant.expires_at, confirm_delegation: false,
    })
    assert.ok(restore.ok(), `Restore fixture grant ${restore.status()}`)
    await expect.poll(async () => (await requester.request.get(`${prefix}/office-roster`)).status(), wait).toBe(200)
    result.restoredFixtureGrant = true
  }
}

async function verifyStaff(context) {
  const agent = fixture.free_recipient_agent_id
  const created = await write(context, 'POST', '/api/rooms', {})
  assert.ok(created.ok())
  const testRoom = (await created.json()).id
  const roomPath = `/api/rooms/${testRoom}`
  await expect.poll(async () => (await context.request.get(roomPath)).status(), wait).toBe(200)
  const page = await context.newPage()
  await enterOffice(page, testRoom, origin)
  await openOfficeDrawer(page, 'menu')
  await page.getByRole('button', { name: '기존 에이전트 초대', exact: true }).click(wait)
  const chooser = page.locator('[data-office-panel="add-staff"]')
  const invite = chooser.locator(`[data-office-invite-id="${agent}"]`)
  if (!await invite.count()) {
    const search = chooser.getByRole('searchbox')
    await search.fill(fixture.agent_names[agent])
  }
  await invite.click(wait)
  const welcome = page.locator('[data-office-panel="new-employee"]')
  await expect(welcome).toBeVisible(wait)
  const canvas = page.locator('canvas[data-office-arrival-id]')
  await expect(canvas).toHaveAttribute('data-office-arrival-id', agent, wait)
  await expect(canvas).toHaveAttribute('data-office-arrival-phase', 'seated', wait)
  await welcome.getByRole('button', { name: '나중에', exact: true }).click(wait)
  const duplicate = await write(context, 'POST', `${roomPath}/agents`, { agent_id: agent, role: 'member' })
  assert.equal(duplicate.status(), 200)
  assert.equal((await duplicate.json()).agent_id, agent)
  const invalidAgent = randomUUID()
  const rejected = await write(context, 'POST', `${roomPath}/agents`, { agent_id: invalidAgent, role: 'member' })
  assert.equal(rejected.status(), 404)
  await expect(roster(page, agent)).toHaveCount(1)
  await expect(roster(page, invalidAgent)).toHaveCount(0)
  await expect(welcome).toHaveCount(0)
  await page.reload()
  await openOfficeDrawer(page, 'roster')
  await expect(roster(page, agent)).toBeVisible(wait)
  await expect(roster(page, agent)).toHaveCount(1)
  await expect(page.locator('canvas[data-engine]')).toBeVisible(wait)
  await expect(canvas).toHaveCount(0)
  await expect(welcome).toHaveCount(0)
  await shot(page, 'single-employee-after-reconnect')
  result.duplicateInvitation = duplicate.status()
  result.failedInvitation = rejected.status()
  result.reconnect = { employeesWithId: 1, replayedArrival: false }
}

try {
  const owner = await loginOfficeContext(browser, fixture, 'manager')
  if (mode === 'retry') await verifyRetry(owner)
  if (mode === 'decisions') await verifyDecisions(owner)
  if (mode === 'staff') await verifyStaff(owner)
} finally {
  await writeFile(join(output, `${mode}.json`), JSON.stringify(result, null, 2))
  await browser.close()
}
