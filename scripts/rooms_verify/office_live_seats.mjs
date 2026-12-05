// Compare the roster, room commands and real Three.js employees on the same room page.
import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { enterOffice, expect, loginOfficeContext } from './office_live_session.mjs'

const timeout = { timeout: 60_000 }
const samples = ['0', '1', '6', '8']
const costume = {
  tint: '#376f88', shape: 'mini', top: 'flower', head: 'mailcap',
  face: 'glasses', neck: 'bell', hand: 'book',
}
const sorted = (values) => [...values].sort()

// Use Three's public devtools observer; the probe never drives the scene.
function observeSeatModels() {
  const hook = new EventTarget()
  window.__THREE_DEVTOOLS__ = hook
  let scene, renderer, lastFrame = -1
  const first = new Map(), visits = new Set()
  let current = [], positions = {}
  hook.addEventListener('observe', ({ detail }) => {
    if (detail.isScene) scene = detail
    if (detail.isWebGLRenderer) renderer = detail
  })
  function frame() {
    requestAnimationFrame(frame)
    if (!scene || !renderer || renderer.info.render.frame <= 0 || renderer.info.render.frame === lastFrame) return
    lastFrame = renderer.info.render.frame
    const ids = [], points = {}
    const leaf = scene.getObjectByName('greenhouse-door-leaf')
    const door = leaf?.parent?.getWorldPosition(leaf.position.clone())
    scene.traverse((object) => {
      const id = object.userData.employeeId
      if (typeof id !== 'string' || !object.visible) return
      ids.push(id)
      points[id] = object.position.toArray()
      if (door && object.position.x < door.x && Math.abs(object.position.z - door.z) < 1.25) visits.add(id)
      if (!first.has(id)) {
        const slots = {}
        let tint
        object.traverse((child) => {
          if (child.material?.userData.palm) tint = '#' + child.material.color.getHexString()
          if (child.name.startsWith('wardrobe-')) slots[child.name.slice(9)] = child.userData.item
        })
        first.set(id, { slots, tint, scale: object.scale.toArray() })
      }
    })
    current = ids
    positions = points
  }
  requestAnimationFrame(frame)
  window.officeSeatModels = () => ({
    frame: lastFrame, staff: current, positions, first: Object.fromEntries(first), greenhouse: [...visits],
  })
}

async function readJson(context, path) {
  const deadline = Date.now() + 20_000
  let response = await context.request.get(path)
  while (response.status() === 429 && Date.now() < deadline) {
    const retrySeconds = Number(response.headers()['retry-after'] ?? 1)
    await delay(Math.max(1, retrySeconds) * 1000)
    response = await context.request.get(path)
  }
  assert.equal(response.status(), 200, 'GET ' + path)
  return response.json()
}

async function write(context, method, path, data, statuses) {
  const csrf = (await context.cookies()).find(cookie => cookie.name === 'moldy_csrf')
  assert.ok(csrf, 'The logged-in fixture must have its own CSRF cookie')
  const response = await context.request.fetch(path, {
    method, headers: { 'X-CSRF-Token': csrf.value }, data,
  })
  assert.ok(statuses.includes(response.status()), method + ' ' + path + ' returned ' + response.status())
  return response
}

async function sendCommand(context, room, operation, fields) {
  const key = randomUUID()
  const response = await write(context, 'POST', '/api/rooms/' + room + '/commands', {
    protocolVersion: '1.0', threadId: room, runId: 'mctl1:' + operation + ':' + key,
    messages: [], state: {}, tools: [], context: [],
    forwardedProps: { moldy: { operation, clientRequestId: key, ...fields } },
  }, [200])
  const receipt = (await response.text()).split('\n').filter(line => line.startsWith('data:'))
    .map(line => JSON.parse(line.slice(5))).find(event => event.name === 'moldy.command_receipt')?.value
  assert.equal(receipt?.status, 'accepted', operation + ' must be accepted')
  assert.equal(receipt.clientRequestId, key)
  return receipt
}

const activeRows = async (context, room) =>
  (await readJson(context, '/api/rooms/' + room + '/assignments?active=true')).items

async function readRoster(context, room) {
  const roster = await readJson(context, '/api/rooms/' + room + '/office-roster')
  const ids = roster.participants.filter(row => row.kind === 'agent').map(row => row.id)
  assert.deepEqual(sorted(ids), sorted(roster.appearances.map(row => row.agent_id)))
  return ids
}

const rosterButtons = page => page.locator('button[data-office-roster-id]')

async function assignedSeats(page) {
  return rosterButtons(page).evaluateAll(nodes => {
    const ordered = []
    for (const node of nodes) {
      const descriptor = node.querySelector('.real-person-meta') ?? node.parentElement.querySelector('.real-person-meta')
      const seat = [...descriptor.querySelectorAll('span')].map(item => item.textContent.trim().match(/^책상 (\d+)$/u)).find(Boolean)
      if (seat) ordered[Number(seat[1]) - 1] = node.dataset.officeRosterId
    }
    return ordered
  })
}

async function verifyEmployees(page, roster, seats) {
  await expect.poll(() => rosterButtons(page).evaluateAll(nodes => nodes.map(n => n.dataset.officeRosterId)), timeout)
    .toEqual(roster)
  await expect.poll(() => assignedSeats(page), timeout).toEqual(seats)
  await expect.poll(() => page.evaluate(() => {
    const sample = window.officeSeatModels?.()
    return sample?.frame > 1 ? [...sample.staff].sort() : null
  }), timeout).toEqual(sorted(seats))
}

async function simpleEntry(context, room, count) {
  const page = await context.newPage()
  try {
    const roster = await readRoster(context, room)
    assert.equal(roster.length, count)
    await enterOffice(page, room)
    await verifyEmployees(page, roster, roster)
    if (!count) await expect(page.getByText('이 룸에 추가한 에이전트가 없습니다.', { exact: true })).toBeVisible()
    return { staff: count, seats: await assignedSeats(page) }
  } catch (error) {
    console.error('Seat entry failure', count, new URL(page.url()).pathname,
      await page.locator('[role=status]').allTextContents(), 'roster:', await rosterButtons(page).count())
    throw error
  } finally { await page.close() }
}

async function provisionalEntry(context, room, order, initialActive) {
  const page = await context.newPage()
  let refused = 0
  const pattern = url =>
    url.pathname === '/api/rooms/' + room + '/assignments' && url.searchParams.get('active') === 'true'
  try {
    await page.route(pattern, route => {
      refused++
      return route.abort('failed')
    })
    await enterOffice(page, room)
    await verifyEmployees(page, order, order.slice(0, 6))
    await expect(page.getByText('업무 확인 중', { exact: true }).first()).toBeVisible()
    assert.ok(refused >= 1)
    const unknown = await page.evaluate(() => window.officeSeatModels())
    await expect.poll(() => page.evaluate(() => window.officeSeatModels().frame), timeout)
      .toBeGreaterThan(unknown.frame + 30)
    const held = await page.evaluate(() => window.officeSeatModels())
    assert.deepEqual(held.positions, unknown.positions, 'Employees may not start breaks with unknown work')
    assert.deepEqual(held.greenhouse, [], 'Handover must wait for verified active work')
    await page.unroute(pattern)
    const beforeRecovery = Date.now()
    await page.bringToFront()
    await expect.poll(async () => {
      const seats = await assignedSeats(page)
      return seats.includes(initialActive)
    }, timeout).toBe(true)
    return { provisional: order.slice(0, 6), restored: await assignedSeats(page), refusedActiveReads: refused,
      stationaryFrames: held.frame - unknown.frame, recoveredAndSwappedMs: Date.now() - beforeRecovery }
  } finally { await page.close() }
}

async function verifyOverflow(context, room, order, initialActive, fixture) {
  const page = await context.newPage()
  const prefix = '/api/rooms/' + room
  const active = new Map()
  const latest = await readJson(context, prefix + '/agents/' + order[0] + '/appearance')
  const appearancePath = prefix + '/agents/' + order[0] + '/appearance'
  const first = [initialActive, ...order.filter(id => id !== initialActive)].slice(0, 6)
  const outside = order.filter(id => !first.includes(id))
  let saved = null, removed = false, removedId, verificationError
  const cancel = async (id) => {
    const assignment = active.get(id)
    assert.ok(assignment, 'Expected a test-created assignment for this employee')
    await sendCommand(context, room, 'room_cancel', { assignmentId: assignment })
    let confirmed = false
    await expect.poll(async () => {
      const row = (await activeRows(context, room)).find(row => row.assignment_id === assignment)
      if (!row) return true
      // A worker that stopped without a confirmed result needs the request owner's decision.
      if (!confirmed && row.wait_reason === 'result_unknown') {
        await sendCommand(context, room, 'room_confirm', {
          taskId: row.task_id, expectedAssignmentId: assignment, decision: 'failure',
        })
        confirmed = true
      }
      return false
    }, { timeout: 120_000, intervals: [1_500, 3_000] }).toBe(true)
    active.delete(id)
  }
  const post = async (id) => {
    const receipt = await sendCommand(context, room, 'room_post', {
      text: '좌석 검수 ' + (fixture.scripted_marker ?? 'E2E_ASK_USER_TEXT'),
      audience: 'room', recipientIds: [{ kind: 'agent', id }],
    })
    assert.equal(receipt.assignmentIds.length, 1)
    active.set(id, receipt.assignmentIds[0])
    return receipt.assignmentIds[0]
  }
  try {
    saved = await (await write(context, 'PUT', appearancePath,
      { expected_version: latest.version, appearance: costume }, [200])).json()
    await enterOffice(page, room)
    await verifyEmployees(page, order, first)
    const model = await page.evaluate(() => window.officeSeatModels())
    assert.deepEqual(model.first[order[0]].slots, {
      head: costume.head, top: costume.top, face: costume.face, neck: costume.neck, hand: costume.hand,
    })
    assert.equal(model.first[order[0]].tint, costume.tint)
    const { appearances } = await readJson(context, prefix + '/office-roster')
    const defaultId = first.find(id => appearances.some(row => row.agent_id === id && row.appearance === null))
    assert.ok(defaultId, 'At least one visible seated employee must have never been styled')
    assert.deepEqual(model.first[defaultId].scale, [1.32, 1.32, 1.32])
    assert.equal(model.first[order[0]].scale[1], 1.32 * .84)
    assert.equal(model.first[defaultId].slots.top, 'sprout')
    assert.equal(model.first[defaultId].slots.hand, 'none')

    const held = []
    for (const id of first.filter(id => id !== initialActive)) held.push(await post(id))
    const overflowTask = await post(outside[0])
    const pendingPeople = async () => sorted((await activeRows(context, room))
      .filter(row => row.status === 'waiting' && row.wait_reason === 'question').map(row => row.assignee.id))
    await expect.poll(pendingPeople, { timeout: 120_000, intervals: [1_500, 3_000] })
      .toEqual(sorted([...first, outside[0]]))
    await verifyEmployees(page, order, first)
    const listOnly = page.locator('[data-office-roster-id="' + outside[0] + '"]')
    const panel = page.locator('.real-person-panel')
    const taskLink = panel.locator('[data-office-assignment-id="' + overflowTask + '"] a')
    await expect.poll(async () => {
      // A required fresh snapshot clears the selected panel while permissions are rechecked.
      // Reopen it from the authorized roster when the actual assignment is available again.
      if (!(await panel.isVisible()) && await listOnly.isVisible()) await listOnly.click()
      return await taskLink.count() === 1 ? await taskLink.getAttribute('href') : ''
    }, timeout).toContain(overflowTask)
    await expect(taskLink).toHaveText(/좌석 검수/u)
    await expect(panel.getByRole('button', { name: '몰디 꾸미기' })).toBeEnabled()
    if (fixture.output) await page.screenshot({ path: path.join(fixture.output, 'eight-staff-overflow.png') })
    console.log('Verified six busy desks and seventh employee assignment in roster panel')
    await panel.getByRole('button', { name: '패널 닫기' }).click()
    await cancel(outside[0])

    // A later-numbered desk starts resting earlier than a lower-numbered desk.
    const oldest = first[4], newer = first[2]
    for (const id of [oldest, newer]) {
      await cancel(id)
      const row = page.locator('[data-office-roster-id="' + id + '"]').locator('..')
      await expect(row.locator('[data-office-work="idle"]')).toBeVisible(timeout)
    }
    const handoverStart = Date.now()
    await post(outside[0])
    const next = first.map(id => id === oldest ? outside[0] : id)
    await verifyEmployees(page, order, next)
    await expect.poll(() => page.evaluate(() => window.officeSeatModels().greenhouse), timeout).toContain(oldest)

    const handoverMs = Date.now() - handoverStart
    removedId = newer
    await write(context, 'DELETE', prefix + '/agents/' + removedId, undefined, [204])
    removed = true
    const afterRemoval = await readRoster(context, room)
    assert.ok(!afterRemoval.includes(removedId))
    const vacancy = afterRemoval.find(id => !next.includes(id))
    const finalSeats = next.map(id => id === removedId ? vacancy : id)
    await verifyEmployees(page, afterRemoval, finalSeats)
    return { initial: first, savedFirstFrame: order[0], defaultFirstFrame: defaultId, busy: held.length + 1,
      listOnly: outside[0], listOnlyAssignment: overflowTask, oldest, newer, afterHandover: next, handoverMs,
      removed: removedId, filledBy: vacancy }
  } catch (error) {
    verificationError = error
    throw error
  } finally {
    await page.close()
    try {
      if (removed) await write(context, 'POST', prefix + '/agents', { agent_id: removedId, role: 'member' }, [200, 201])
      for (const [id] of active) await cancel(id)
      await expect.poll(async () => (await activeRows(context, room)).map(row => row.assignee.id), timeout)
        .toEqual([initialActive])
    } catch (cleanupError) {
      if (verificationError)
        throw new AggregateError([verificationError, cleanupError], 'Seat verification and cleanup both failed')
      throw cleanupError
    } finally {
      if (saved) await write(context, 'PUT', appearancePath, {
        expected_version: saved.version, appearance: latest.appearance,
      }, [200])
    }
  }
}

export async function runSeats(browser, fixture) {
  const rooms = fixture.room_ids_by_count ?? fixture.room_ids
  assert.ok(samples.every(n => rooms[n]), 'The seat fixture must contain stable 0/1/6/8 rooms')
  const context = await loginOfficeContext(browser, fixture, 'manager', { reducedMotion: 'no-preference' })
  try {
    await context.addInitScript(observeSeatModels)
    const cases = []
    for (const n of ['0', '1', '6']) {
      cases.push(await simpleEntry(context, rooms[n], Number(n)))
      console.log('Verified room seats:', n)
    }
    const roster = await readRoster(context, rooms['8'])
    assert.equal(roster.length, 8)
    const active = await activeRows(context, rooms['8'])
    assert.equal(active.length, 1, 'The fixture must contain one pre-existing assignment')
    const initialActive = active[0].assignee.id
    assert.ok(roster.indexOf(initialActive) >= 6)
    const provisional = await provisionalEntry(context, rooms['8'], roster, initialActive)
    console.log('Verified provisional seating and real work recovery in', provisional.recoveredAndSwappedMs, 'ms')
    const overflow = await verifyOverflow(context, rooms['8'], roster, initialActive, fixture)
    return { cases, provisional, overflow }
  } finally { await context.close() }
}
