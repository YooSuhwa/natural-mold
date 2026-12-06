import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, enterOffice, expect, loginOfficeContext, openOfficeDrawer } from './office_live_session.mjs'

const [origin, fixtureFile, output, mode = 'all'] = process.argv.slice(2)
assert.ok(['all', 'staff', 'tabs', 'touch', 'seasonal'].includes(mode))
assert.equal(new URL(origin).hostname, '127.0.0.1')
assert.ok(fixtureFile && output, 'Expected the isolated Room fixture and capture directory')
const fixture = { ...JSON.parse(await readFile(fixtureFile, 'utf8')), app_url: origin }
const wait = { timeout: 45_000 }
await mkdir(output, { recursive: true })
const browser = await chromium.launch({
  channel: 'chromium',
  args: process.platform === 'darwin' ? ['--use-gl=angle', '--use-angle=metal'] : [],
})
const results = {}
let page
let cleanupSeasonalRoom

try {
  const touch = mode === 'touch'
  const context = await loginOfficeContext(browser, fixture, 'manager', touch ? {
    viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true,
  } : {})
  const csrf = (await context.cookies()).find(({ name }) => name === 'moldy_csrf').value
  const headers = { 'X-CSRF-Token': csrf }

  async function createRoom() {
    const response = await context.request.post('/api/rooms', { headers, data: {} })
    assert.ok(response.ok())
    const { id } = await response.json()
    await expect.poll(async () => (await context.request.get('/api/rooms/' + id)).status(), wait).toBe(200)
    return id
  }

  const room = await createRoom()
  const roomPath = '/api/rooms/' + room
  if (mode === 'seasonal')
    cleanupSeasonalRoom = () => context.request.delete(roomPath, { headers })
  const agent = fixture.free_recipient_agent_id
  assert.equal((await context.request.post(roomPath + '/agents', {
    headers, data: { agent_id: agent, role: 'member' },
  })).status(), 201)
  page = await context.newPage()
  if (mode === 'seasonal') await page.addInitScript(() => {
    const hook = new EventTarget()
    window.__THREE_DEVTOOLS__ = hook
    hook.addEventListener('observe', ({ detail: scene }) => {
      if (!scene.isScene) return
      const mailboxSkins = new Set()
      window.officeMailArt = () => {
        const posts = [], outfits = []
        scene.traverseVisible(object => {
          const skin = object.userData.officePostSkin
          if (skin) {
            const letter = object.parent
            posts.push({ skin, place: letter.name, parent: letter.parent.name, id: letter.userData.officeAssignmentId })
          }
          if (object.name.startsWith('office-courier-outfit-'))
            outfits.push(object.name.replace('office-courier-outfit-', ''))
        })
        return { posts, outfits, mailboxSkins: [...mailboxSkins] }
      }
      scene.onAfterRender = () => {
        for (const { place, skin } of window.officeMailArt().posts)
          if (place === 'office-mailbox-post') mailboxSkins.add(skin)
      }
    })
  })
  if (touch) {
    const cdp = await context.newCDPSession(page)
    await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 })
  }
  const canvas = page.locator('.real-room-canvas canvas')
  const shot = name => page.screenshot({ path: join(output, name + '.png') })
  const check = (name, value) => expect(canvas).toHaveAttribute('data-office-' + name, String(value), wait)
  const counts = async () => JSON.parse((await canvas.getAttribute('data-office-mailbox-slots')) ?? '[]')
  const button = (surface, name) => surface.getByRole('button', { name, exact: true })
  const activate = target => touch ? target.tap(wait) : target.click(wait)
  const postPath = roomPath + '/commands'

  function receipt(text) {
    const event = text.split('\n').filter(row => row.startsWith('data: '))
      .map(row => JSON.parse(row.slice(6))).find(row => row.name === 'moldy.command_receipt')
    assert.ok(event, 'Expected the server command receipt')
    return event.value
  }

  function command(roomId, name, parameters) {
    const clientRequestId = randomUUID()
    return { threadId: roomId, runId: 'mctl1:' + name + ':' + clientRequestId, protocolVersion: '1.0',
      messages: [], tools: [], context: [], state: {},
      forwardedProps: { moldy: { operation: name, clientRequestId, ...parameters } },
    }
  }

  async function write(payload, roomId = room) {
    const response = await context.request.post('/api/rooms/' + roomId + '/commands', {
      headers: { ...headers, Accept: 'text/event-stream' },
      data: payload,
    })
    const text = await response.text()
    assert.equal(response.status(), 200, 'Room command failed: ' + text.slice(0, 360))
    return receipt(text)
  }

  async function openScene() {
    await expect(page.locator('main[data-office-room-status]')).toHaveAttribute('data-office-room-status', 'ready', wait)
    await expect(canvas).toBeVisible(wait)
    await expect(canvas).toHaveAttribute('data-office-reception-waiting', /^\d+$/, wait)
  }

  async function focusReception() {
    await openOfficeDrawer(page, 'menu', activate)
    await activate(button(page, '접수대'))
    await activate(button(page, '메뉴'))
  }

  async function sendFromOffice(target, title, marker = 'E2E_ROOM_HANDOFF_STABLE') {
    if (target === 'direct') {
      await openOfficeDrawer(page, 'roster', activate)
      await activate(page.locator(`[data-office-roster-id="${agent}"]`))
      await activate(page.locator('[data-office-person-request]'))
    } else {
      await openOfficeDrawer(page, 'menu', activate)
      await activate(page.locator('[data-office-reception-request]'))
    }
    const form = page.locator('.office-room-console')
    await form.locator('textarea').fill(title + ' ' + marker)
    const [response] = await Promise.all([
      page.waitForResponse(item => new URL(item.url()).pathname === postPath &&
        item.request().method() === 'POST', wait),
      activate(button(form, '보내기')),
    ])
    assert.equal(response.status(), 200)
    await expect(form).toContainText('룸에 보냈어요.', wait)
    const data = response.request().postDataJSON()
    // Replaying the exact observed browser command verifies a stable server receipt.
    // Playwright may discard a consumed streaming response body after UI updates.
    const sent = { data, receipt: await write(data) }
    return sent
  }

  async function observedPost(id) {
    const response = await context.request.get(roomPath + '/snapshot')
    assert.ok(response.ok())
    return (await response.json()).messages.find(message => message.id === id)
  }

  async function proveDelivery(assignmentId, recipient, drop, name) {
    await check('courier-assignment', assignmentId)
    await check('courier-recipient', recipient)
    if (name) {
      await check('courier-phase', 'flying')
      await page.waitForTimeout(650)
      await check('courier-phase', 'flying')
      await shot(name + '-flying')
    }
    await check('courier-drops', drop)
    if (name) {
      await page.locator(`[data-office-agent-id="${recipient}"]`).click(wait)
      await check('courier-phase', 'idle')
      await shot(name + '-on-desk')
      await button(page.locator('[data-office-panel="person"]'), '패널 닫기').click(wait)
      await button(page, '전체 보기').click(wait)
    }
    await check('courier-phase', 'idle')
    if (name) await shot(name + '-returned')
  }

  if (touch) {
    await enterOffice(page, room, origin, activate)
    await openScene()
    const metrics = await page.evaluate(() => ({
      hasTouch: navigator.maxTouchPoints > 0,
      viewportWidth: document.documentElement.clientWidth,
    }))
    assert.deepEqual(metrics, { hasTouch: true, viewportWidth: 390 })
    const pending = await sendFromOffice('automatic', '터치로 접수한 담당 미정 요청')
    assert.ok(pending.receipt.requestId)
    assert.equal(pending.receipt.assignmentIds, undefined)
    await check('reception-pending', 1)
    await check('reception-chimes', 1)
    await focusReception()
    await shot('06-touch-reception')
    results.touch = { width: 390, requestFromTouch: true, visibleUnassignedEnvelope: true }
  }

  if (mode === 'seasonal') {
    const skins = { default: '기본', christmas: '크리스마스', halloween: '할로윈' }
    const otherAgent = fixture.scripted_recipient_agent_id
    assert.equal((await context.request.post(roomPath + '/agents', {
      headers, data: { agent_id: otherAgent, role: 'member' },
    })).status(), 201)
    const art = () => page.evaluate(() => window.officeMailArt?.())
    async function skinOption(skin) {
      await openOfficeDrawer(page, 'menu')
      return button(page.getByRole('group', { name: '스킨', exact: true }), skins[skin])
    }
    async function selectSkin(skin) {
      const option = await skinOption(skin)
      await option.click(wait)
      await expect(option).toHaveAttribute('aria-pressed', 'true')
      await button(page, '메뉴').click(wait)
      await expect.poll(async () => (await art())?.outfits, wait).toEqual([skin])
    }
    async function hasPost(place, skin, fields = {}) {
      await expect.poll(async () => (await art())?.posts, wait)
        .toEqual(expect.arrayContaining([expect.objectContaining({ place, skin, ...fields })]))
    }
    async function sawMailbox(skin) {
      await expect.poll(async () => (await art())?.mailboxSkins, wait).toContain(skin)
    }
    await enterOffice(page, room, origin)
    await openScene()
    await selectSkin('christmas')
    const intake = await sendFromOffice('automatic', '크리스마스 엽서 검수', 'E2E_ASK_USER_TEXT')
    assert.ok(intake.receipt.taskId)
    assert.equal(intake.receipt.assignmentIds, undefined)
    await check('reception-pending', 1)
    await hasPost('office-shared-post', 'christmas')
    await focusReception()
    await page.waitForTimeout(800)
    await shot('01-christmas-intake')
    await button(page, '전체 보기').click(wait)
    const option = await skinOption('halloween')
    const first = await write(command(room, 'room_assign', {
      taskId: intake.receipt.taskId, expectedAssignmentId: null, agentId: agent,
    }))
    await check('courier-assignment', first.assignmentId)
    await sawMailbox('christmas')
    await check('courier-phase', 'flying')
    await hasPost('dispatch-envelope', 'christmas', { parent: 'courier-beak' })
    await shot('02-christmas-flight')
    await option.click(wait)
    await expect.poll(async () => (await art())?.outfits, wait).toEqual(['halloween'])
    await check('courier-assignment', first.assignmentId)
    await check('courier-phase', 'flying')
    await hasPost('dispatch-envelope', 'halloween', { parent: 'courier-beak' })
    await button(page, '메뉴').click(wait)
    await shot('03-same-flight-halloween')
    await hasPost('delivered-work-envelope', 'halloween', { id: first.assignmentId })
    await check('courier-drops', 1)
    await check('courier-phase', 'idle')
    const next = await sendFromOffice('automatic', '할로윈 호박 엽서 검수', 'E2E_ASK_USER_TEXT')
    assert.ok(next.receipt.taskId)
    await check('reception-pending', 1)
    await hasPost('office-shared-post', 'halloween')
    await focusReception()
    await page.waitForTimeout(800)
    await shot('04-halloween-intake')
    await button(page, '전체 보기').click(wait)
    const second = await write(command(room, 'room_assign', {
      taskId: next.receipt.taskId, expectedAssignmentId: null, agentId: otherAgent,
    }))
    await check('courier-recipient', otherAgent)
    await sawMailbox('halloween')
    await hasPost('dispatch-envelope', 'halloween', { parent: 'courier-beak' })
    await hasPost('delivered-work-envelope', 'halloween', { id: second.assignmentId })
    await check('courier-phase', 'idle')
    await check('courier-drops', 2)
    await page.locator(`[data-office-agent-id="${otherAgent}"]`).click(wait)
    await page.waitForTimeout(800)
    await shot('05-halloween-at-desk')
    await button(page.locator('[data-office-panel="person"]'), '패널 닫기').click(wait)
    await selectSkin('default')
    await hasPost('delivered-work-envelope', 'default', { id: second.assignmentId })
    await check('courier-drops', 2)
    await check('courier-deliveries', 2)
    results.seasonal = { intakeAndMailbox: ['christmas', 'halloween'], switchedInFlight: true,
      retainedAssignee: true, drops: 2, returnedToDefault: true }
  }

  if (mode === 'tabs') {
    await enterOffice(page, room, origin)
    await openScene()
    const observer = await context.newPage()
    await enterOffice(observer, room, origin)
    await expect(observer.locator('main[data-office-room-status]')).toHaveAttribute('data-office-room-status', 'ready', wait)
    await page.bringToFront()
    await openScene()
    await sendFromOffice('automatic', '동시 열람 접수 검수')
    await check('reception-pending', 1)
    await check('reception-chimes', 1)
    await observer.bringToFront()
    const observerCanvas = observer.locator('.real-room-canvas canvas')
    await expect(observerCanvas).toHaveAttribute('data-office-reception-pending', '1', wait)
    await expect(observerCanvas).toHaveAttribute('data-office-reception-chimes', '1', wait)
    results.tabs = { openBeforeReceipt: 2, pendingInEach: 1, visualChimesInEach: 1 }
  }

  if (mode === 'all') {
    // In mention-only mode the accepted request really has no assignment yet.
    await enterOffice(page, room, origin)
    await openScene()
    await expect.poll(counts, wait).toEqual([{ id: agent, count: 0 }])
    const ordinary = await write(command(room, 'room_post', { text: '편지함과 관계없는 일반 대화' }))
    assert.equal(ordinary.requestId, undefined)
    const ordinaryPost = await observedPost(ordinary.messageId)
    assert.ok(ordinaryPost)
    assert.equal(ordinaryPost.workRequest, undefined)
    await check('reception-chimes', 0)
    await check('reception-waiting', 0)

    const pending = await sendFromOffice('automatic', '디자인 자료 검토 요청')
    assert.ok(pending.receipt.requestId && pending.receipt.taskId)
    assert.equal(pending.receipt.assignmentIds, undefined)
    assert.equal((await observedPost(pending.receipt.messageId)).workRequest, true)
    await check('reception-pending', 1)
    await check('reception-waiting', 1)
    await check('reception-chimes', 1)
    await check('courier-deliveries', 0)
    await focusReception()
    await shot('01-received-unassigned')

    const otherTab = await context.newPage()
    await enterOffice(otherTab, room, origin)
    await expect(otherTab.locator('main[data-office-room-status]')).toHaveAttribute('data-office-room-status', 'ready', wait)
    const otherCanvas = otherTab.locator('.real-room-canvas canvas')
    await expect(otherCanvas).toHaveAttribute('data-office-reception-pending', '1', wait)
    await expect(otherCanvas).toHaveAttribute('data-office-reception-chimes', '0', wait)
    await otherTab.close()

    await page.reload()
    await openScene()
    await check('reception-pending', 1)
    await check('reception-chimes', 0)
    await check('courier-deliveries', 0)
    const duplicate = await write(pending.data)
    assert.equal(duplicate.messageId, pending.receipt.messageId)
    assert.equal(duplicate.requestId, pending.receipt.requestId)
    await check('reception-pending', 1)
    await check('reception-chimes', 0)
    await focusReception()
    await shot('02-reconnected-same-envelope')
    const assigned = await write(command(room, 'room_assign', {
      taskId: pending.receipt.taskId, expectedAssignmentId: null, agentId: agent,
    }))
    assert.ok(assigned.assignmentId)
    await check('reception-pending', 0)
    await expect.poll(counts, wait).toEqual([{ id: agent, count: 1 }])
    await shot('03-assigned-to-mailbox')
    await button(page, '전체 보기').click(wait)
    await proveDelivery(assigned.assignmentId, agent, 1, '04-courier')
    await check('reception-waiting', 0)
    await check('reception-chimes', 0)
    results.pending = { visibleInSecondTab: true, retainedOnReconnect: true, duplicateMessageId: true, deliveredAfterAssignment: true }

    const direct = await sendFromOffice('direct', '직접 지목한 업무')
    assert.equal(direct.receipt.assignmentIds.length, 1)
    await proveDelivery(direct.receipt.assignmentIds[0], agent, 2)
    const replayed = await write(direct.data)
    assert.deepEqual(replayed.assignmentIds, direct.receipt.assignmentIds)
    await check('reception-chimes', 1)
    await check('courier-deliveries', 2)
    results.direct = { assignedRecipient: true, replayedAssignmentId: true, drops: 1 }

    assert.ok((await context.request.patch(roomPath, { headers, data: { response_mode: 'automatic' } })).ok())
    await openOfficeDrawer(page, 'menu')
    await page.getByText('사무실 환경', { exact: true }).click(wait)
    await page.getByRole('checkbox', { name: '접수 종소리 끄기' }).check(wait)
    const audioBefore = await canvas.getAttribute('data-office-reception-sounded')
    await check('reception-receipts', 1)
    const automatic = await sendFromOffice('automatic', '서버가 자동 배정하는 업무')
    assert.ok(automatic.receipt.requestId && automatic.receipt.taskId)
    assert.equal(automatic.receipt.assignmentIds, undefined)
    let assignedAutomatically
    await expect.poll(async () => {
      const snapshot = await context.request.get(roomPath + '/snapshot')
      const body = await snapshot.json()
      assignedAutomatically = body.assignments.find(row => row.messageId === automatic.receipt.messageId)
      return assignedAutomatically?.assignee.id
    }, wait).toBe(agent)
    await proveDelivery(assignedAutomatically.id, agent, 3)
    await check('reception-receipts', 2)
    await check('reception-chimes', 2)
    await check('reception-sounded', audioBefore)
    results.automatic = { assignedByServer: true, mutedVisualCue: true, drops: 1 }

    await page.reload()
    await openScene()
    await check('courier-deliveries', 0)
    await check('reception-chimes', 0)
    await check('reception-waiting', 0)
    results.reconnect = { historicalDeliveriesReplayed: 0, historicalChimesReplayed: 0 }

    await canvas.evaluate(el => {
      window.officeCourierOrder = []
      new MutationObserver(() => {
        const key = el.dataset.officeCourierAssignment
        if (key && window.officeCourierOrder.at(-1) !== key) window.officeCourierOrder.push(key)
      }).observe(el, { attributes: true, attributeFilter: ['data-office-courier-assignment'] })
    })
    const queued = []
    for (const label of ['첫 번째', '두 번째', '세 번째']) {
      const accepted = await write(command(room, 'room_post', {
        text: label + ' 순서 검수 E2E_ROOM_HANDOFF_STABLE',
        recipientIds: [{ kind: 'agent', id: agent }],
      }))
      queued.push(accepted.assignmentIds[0])
    }
    await check('courier-drops', 3)
    await check('courier-phase', 'idle')
    assert.deepEqual(await page.evaluate(() => window.officeCourierOrder), queued)
    await check('reception-waiting', 0)
    results.queue = { acceptedAndDeliveredInOrder: 3 }
  }

  if (mode === 'all' || mode === 'staff') await verifyStaff()

  async function verifyStaff() {
    const otherRoom = await createRoom()
    const staffPath = '/api/rooms/' + otherRoom
    const source = await context.request.get('/api/agents/' + agent)
    assert.ok(source.ok(), 'Read the isolated fixture agent model')
    const model_id = (await source.json()).model?.id
    assert.ok(model_id)
    const staffIds = []
    for (let i = 1; i <= 7; i++) {
      const response = await context.request.post('/api/agents', {
        headers,
        data: { name: '편지 검수 ' + i, system_prompt: '업무 요청을 검토하고 응답합니다.', model_id },
      })
      assert.equal(response.status(), 201, 'Create a real office employee')
      staffIds.push((await response.json()).id)
    }
    const candidates = await context.request.get(staffPath + '/agent-candidates?limit=100')
    assert.ok(candidates.ok())
    const invitable = new Set((await candidates.json()).items.map(row => row.agent_id))
    assert.ok(staffIds.every(id => invitable.has(id)), 'The fixture employees must be accepted by room authorization')
    for (const id of staffIds.slice(0, 6)) {
      assert.equal((await context.request.post(staffPath + '/agents', {
        headers, data: { agent_id: id, role: 'member' },
      })).status(), 201)
    }
    // Keep the first six seats busy using the scripted model's normal question wait.
    // This prevents the normal work-priority seat rotation from immediately seating the seventh.
    const occupied = await write(command(otherRoom, 'room_post', {
      text: '여섯 직원 업무 대기 E2E_ASK_USER_TEXT',
      recipientIds: staffIds.slice(0, 6).map(id => ({ kind: 'agent', id })),
    }), otherRoom)
    assert.equal(occupied.assignmentIds.length, 6)
    await enterOffice(page, otherRoom, origin)
    await openScene()
    await expect.poll(async () => (await counts()).length, wait).toBe(6)
    assert.equal((await context.request.post(staffPath + '/agents', {
      headers, data: { agent_id: staffIds[6], role: 'member' },
    })).status(), 201)
    await expect.poll(async () => (await counts()).length, wait).toBe(7)
    assert.equal(new Set((await counts()).map(({ id }) => id)).size, 7)
    const labels = page.locator('[data-office-agent-id]')
    await expect(labels).toHaveCount(6, wait)
    const seated = await labels.evaluateAll(items => items.map(el => el.dataset.officeAgentId))
    const standing = (await counts()).find(({ id }) => !seated.includes(id)).id
    const standingReceipt = await write(command(otherRoom, 'room_post', {
      text: '책상 없는 직원의 편지 검수 E2E_ASK_USER_TEXT',
      recipientIds: [{ kind: 'agent', id: standing }],
    }), otherRoom)
    await expect.poll(async () => (await counts()).find(({ id }) => id === standing)?.count, wait).toBe(1)
    await check('courier-deliveries', 0)
    await focusReception()
    await shot('05-seven-mailboxes')
    // Remove another member while the seventh's envelope is still waiting. Its ID
    // and count must never migrate to whichever slot occupies the old coordinates.
    const removed = staffIds[0]
    assert.notEqual(removed, standing)
    const removedMember = await context.request.delete(staffPath + '/agents/' + removed, { headers })
    assert.ok(removedMember.ok())
    await expect.poll(async () => (await counts()).length, wait).toBe(6)
    const remaining = await counts()
    assert.ok(remaining.every(({ id }) => id !== removed))
    assert.ok(remaining.some(({ id }) => id === standing))
    assert.equal(remaining.filter(({ id, count }) => id !== standing && count > 0).length, 0)
    await expect(page.locator(`[data-office-agent-id="${standing}"]`)).toHaveCount(1, wait)
    await proveDelivery(standingReceipt.assignmentIds[0], standing, 1)
    results.staff = { startedWithSix: true, slots: 7, seatlessEnvelope: true, seatlessDeliveries: 0, deliveredToOwnSeatAfterRemoval: true }
  }
} catch (error) {
  await page?.screenshot({ path: join(output, 'reception-failure.png') }).catch(() => {})
  throw error
} finally {
  await writeFile(join(output, mode === 'all' ? 'reception.json' : `reception-${mode}.json`), JSON.stringify(results, null, 2))
  await cleanupSeasonalRoom?.().catch(() => {})
  await browser.close()
}
