import assert from 'node:assert/strict'
import { access, unlink, writeFile } from 'node:fs/promises'

const ui = { timeout: 45_000 }
const completion = { timeout: 120_000 }
const idAttr = 'data-moldy-message-id'
const assignmentAttr = 'data-room-assignment-id'
const statusAttr = 'data-room-assignment-status'
const pending = /^(queued|running|waiting)$/
const agentRoles = ['조사', '검토']
const agentLabels = agentRoles.map((role) => `조사 · ${role}`)

function assignmentCard(row) {
  return row.locator(`[data-room-request-id] [${assignmentAttr}][${statusAttr}]`)
}

async function checkChoices(page, state, expect) {
  const chooser = page.getByRole('button', { name: '참여자 멘션', exact: true })
  await chooser.click()
  const options = [state.agent_a, state.agent_b].map((id) =>
    page.locator(`[role="option"][data-moldy-participant-id="${id}"]`))
  for (const option of options) await expect(option).toBeVisible(ui)
  for (const [index, option] of options.entries()) {
    await expect(option).toContainText(agentLabels[index], ui)
  }
  await page.keyboard.press('Escape')
  await expect(options[0]).toBeHidden(ui)
}

async function linkFor(row, expect) {
  const request = row.locator('[data-room-request-id]').first()
  const card = assignmentCard(row)
  await expect(card).toHaveCount(1, ui)
  const [requestId, assignmentId] = await Promise.all([
    request.getAttribute('data-room-request-id'), card.getAttribute(assignmentAttr),
  ])
  assert.ok(requestId && assignmentId)
  return { requestId, assignmentId }
}

async function checkAuthor(row, id, kind, side, expect) {
  await expect(row).toHaveCount(1, ui)
  await expect(row).toHaveAttribute('data-moldy-author-id', id, ui)
  await expect(row).toHaveAttribute('data-moldy-author-kind', kind, ui)
  await expect(row).toHaveAttribute('data-room-side', side, ui)
  const author = row.locator(`button[data-room-participant-id="${id}"]`)
  await expect(author.getByText(kind === 'user' ? '사람' : '에이전트', { exact: true })).toBeVisible(ui)
  await expect(author.getByText('나', { exact: true })).toHaveCount(side === 'self' ? 1 : 0, ui)
}

async function checkedResult(region, assignmentId, authorId, expect) {
  const row = region.locator(`[${idAttr}][${assignmentAttr}="${assignmentId}"]`)
  await expect(row).toBeVisible(completion)
  await checkAuthor(row, authorId, 'agent', 'other', expect)
  const id = await row.getAttribute(idAttr)
  assert.ok(id)
  return id
}

async function viewProfile(row, authorId, name, role, ownerName, expect) {
  const button = row.locator(`button[data-room-participant-id="${authorId}"]`)
  await button.click()
  const profile = row.page().locator(`[data-room-namecard-id="${authorId}"]`)
  await expect(profile).toBeVisible(ui)
  await expect(profile.locator('[data-room-profile-name]')).toContainText(name, ui)
  await expect(profile.locator('[data-room-profile-role]')).toHaveText(role, ui)
  await expect(profile.locator('[data-room-profile-owner]')).toContainText(ownerName, ui)
  await row.page().keyboard.press('Escape')
  await expect(profile).toBeHidden(ui)
}

async function receivedRowIds(region) {
  return region.locator(`[${idAttr}]`).evaluateAll((rows, attr) =>
    rows.map((row) => row.getAttribute(attr)), idAttr)
}

async function checkDetail({ session, owner, links, messages, roomId, apiBase, roomRow, snapshot, expect }) {
  const { page } = session
  const data = await snapshot(session)
  for (const [i, link] of links.entries()) {
    const assignments = data.assignments.filter((item) => item.id === link.assignmentId)
    assert.equal(assignments.length, 1)
    const [item] = assignments
    assert.equal(item.requestId, link.requestId)
    assert.equal(item.messageId, messages[i])
    assert.equal(item.attemptNo, 1)
    // Both users retain their membership and agent grants throughout these two requests.
    assert.equal(item.detailAllowed, i === owner)
    const open = assignmentCard(roomRow(page, messages[i])).locator('[data-room-action="open-assignment"]')
    const base = `/api/rooms/${roomId}/assignments/${item.id}`
    if (!item.detailAllowed) {
      await expect(open).toHaveCount(0, ui)
      const denied = await session.context.request.get(new URL(base + '/snapshot', apiBase).href)
      assert.equal(denied.status(), 404)
      continue
    }
    await expect(open).toBeVisible(ui)
    const [detail] = await Promise.all([
      page.waitForResponse((res) => new URL(res.url()).pathname === base + '/snapshot', ui),
      open.click(),
    ])
    assert.equal(detail.status(), 200)
    const result = await detail.json()
    assert.equal(result.roomId, roomId)
    assert.equal(result.assignmentId, item.id)
    assert.ok(result.assignments.every((assignment) => assignment.id === item.id))
    assert.ok(result.items.every((entry) => entry.assignmentId === item.id))
    const panel = page.getByRole('dialog', { name: '배정 상세', exact: true })
    await expect(panel).toBeVisible(ui)
    await expect.poll(() => session.wire.report().startedDetails, ui).toBeGreaterThan(0)
    await page.keyboard.press('Escape')
    await expect(panel).toBeHidden(ui)
  }
}

export async function assignments({ requester, manager, state, expect, roomRow, send, roomRegion, snapshot }) {
  const sessions = [requester, manager]
  await Promise.all([
    requester.page.setViewportSize({ width: 1280, height: 900 }),
    manager.page.setViewportSize({ width: 390, height: 844 }),
  ])
  await Promise.all(sessions.map(({ page }) => checkChoices(page, state, expect)))
  await Promise.all([state.edit_barrier, state.short_barrier].map((file) =>
    writeFile(file, '', { flag: 'wx', mode: 0o600 })))
  const directMessageIds = await Promise.all([
    send(requester, 'E2E_VISUAL_SLOW_STREAM 자료 조사 요청', { agentId: state.agent_a }),
    send(manager, 'E2E_ROOM_LITERAL_MENTION 검토 요청', { agentId: state.agent_b }),
  ])
  await Promise.all([state.edit_started, state.short_started].map((file) =>
    expect.poll(() => access(file).then(() => true, () => false), completion).toBe(true)))
  assert.notEqual(...directMessageIds)
  const links = await Promise.all(directMessageIds.map((id, index) =>
    linkFor(roomRow(sessions[index].page, id), expect)))
  const assignmentIds = links.map((item) => item.assignmentId)
  const requestIds = links.map((item) => item.requestId)
  assert.notEqual(...assignmentIds)
  assert.notEqual(...requestIds)

  // Observe the two distinct live cards before navigation and keep the detail panel closed.
  await Promise.all(sessions.flatMap(({ page }, viewer) => directMessageIds.map(async (id, author) => {
    const row = roomRow(page, id)
    await checkAuthor(row, sessions[author].account.id, 'user', viewer === author ? 'self' : 'other', expect)
    await expect(assignmentCard(row)).toHaveAttribute(assignmentAttr, assignmentIds[author], ui)
    await expect(assignmentCard(row)).toHaveAttribute(statusAttr, pending, ui)
  })))
  await unlink(state.short_barrier)
  await Promise.all(sessions.map(({ page }) => page.reload({ waitUntil: 'domcontentloaded' })))
  await expect(roomRow(manager.page, directMessageIds[0])).toBeVisible(ui)
  await manager.context.setOffline(true)
  try {
    await expect.poll(() => manager.page.evaluate(() => navigator.onLine), ui).toBe(false)
    const shortCard = assignmentCard(roomRow(requester.page, directMessageIds[1]))
    await expect(shortCard).toHaveAttribute(statusAttr, 'completed', completion)
    const longCard = assignmentCard(roomRow(requester.page, directMessageIds[0]))
    await expect(longCard).toHaveAttribute(statusAttr, pending, ui)
    const original = roomRow(requester.page, directMessageIds[0])
    await original.locator('[data-room-action="edit"]').click()
    await requester.page.locator('[data-room-edit-text]').fill('수정된 조사 요청입니다.')
    await requester.page.locator('[data-room-action="save"]').click()
    await expect(original).toHaveAttribute('data-moldy-message-version', '2', ui)
    await expect(assignmentCard(original)).toHaveAttribute(assignmentAttr, assignmentIds[0])
  } finally {
    await unlink(state.edit_barrier)
    await manager.context.setOffline(false)
  }
  const agentIds = [state.agent_a, state.agent_b]
  const projections = await Promise.all(sessions.map(async ({ page }) => {
    const results = await Promise.all(links.map(async (link, index) => {
      const row = roomRow(page, directMessageIds[index])
      await expect(assignmentCard(row)).toHaveAttribute(statusAttr, 'completed', completion)
      assert.deepEqual(await linkFor(row, expect), link)
      return checkedResult(roomRegion(page), link.assignmentId, agentIds[index], expect)
    }))
    return results
  }))
  assert.deepEqual(projections[0], projections[1])
  const resultMessageIds = projections[0]
  assert.notEqual(...resultMessageIds)
  await expect(roomRow(manager.page, directMessageIds[0])).toContainText('수정된 조사 요청입니다.', ui)
  await expect(roomRow(requester.page, directMessageIds[0]).locator('[data-room-action="retry-assignment"]')).toBeVisible(ui)
  for (const { page } of sessions) {
    const quotedMention = roomRow(page, resultMessageIds[1])
    await expect(quotedMention).toContainText('@검토 지금 실행', ui)
    await expect(quotedMention.locator('[data-moldy-recipient-id]')).toHaveCount(0)
  }

  await Promise.all(sessions.map((session, owner) => checkDetail({
    session, owner, links, messages: directMessageIds, roomId: state.room_id,
    apiBase: owner === 0 ? state.api_url : state.second_api_url, roomRow, snapshot, expect,
  })))
  await Promise.all(sessions.map(({ page }, i) =>
    viewProfile(roomRow(page, resultMessageIds[i]), agentIds[i], agentLabels[i], agentRoles[i],
      sessions[1 - i].account.name, expect)))
  const replyMessageIds = await Promise.all([
    send(requester, '첫 번째 조사 결과에 답합니다.', { replyTo: resultMessageIds[0], humansOnly: true }),
    send(manager, '두 번째 조사 결과에 답합니다.', { replyTo: resultMessageIds[1], humansOnly: true }),
  ])
  assert.notEqual(...replyMessageIds)
  await Promise.all(sessions.map(async (session, viewer) => {
    const { page } = session
    for (const [i, id] of replyMessageIds.entries()) {
      const reply = roomRow(page, id)
      await checkAuthor(reply, sessions[i].account.id, 'user', viewer === i ? 'self' : 'other', expect)
      const quoted = reply.locator(`[data-room-reply-to="${resultMessageIds[i]}"]`)
      await expect(quoted).toBeVisible(ui)
      await expect(quoted).toContainText(agentLabels[i], ui)
    }
    const initial = await receivedRowIds(roomRegion(page))
    await page.reload({ waitUntil: 'domcontentloaded' })
    await expect.poll(() => receivedRowIds(roomRegion(page)), ui).toEqual(initial)
    assert.equal(new Set(initial).size, initial.length, 'Duplicate timeline message after reconnect')
    for (const [i, id] of resultMessageIds.entries()) {
      await checkAuthor(roomRow(page, id), agentIds[i], 'agent', 'other', expect)
    }
    const latest = await snapshot(session)
    const projected = latest.messages.map((row) => row.id)
    for (const id of [...directMessageIds, ...resultMessageIds, ...replyMessageIds]) {
      assert.equal(projected.filter((key) => key === id).length, 1)
    }
    for (const [i, resultId] of resultMessageIds.entries()) {
      const result = latest.messages.find((row) => row.id === resultId)
      const reply = latest.messages.find((row) => row.id === replyMessageIds[i])
      assert.equal(result.assignmentId, assignmentIds[i])
      assert.equal(reply.replyToId, resultId)
    }
  }))
  return { directMessageIds, requestIds, assignmentIds, resultMessageIds, replyMessageIds }
}
