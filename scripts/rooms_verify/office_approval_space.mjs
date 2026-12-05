// Observe a running production room through Three's devtools hook. All room reads are non-mutating.
import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium, expect, loginOfficeContext } from './office_live_session.mjs'

const [gateway, accountsPath, roomId, output, expected = '8'] = process.argv.slice(2)
if (!gateway || !accountsPath || !roomId || !output)
  throw Error('Usage: node office_approval_space.mjs <gateway> <private-fixture> <room-id> <output> [expected-total]')
const total = Number(expected)
assert.ok(Number.isSafeInteger(total) && total > 6, 'Use a fixture with overflowing approval slots')
const fixture = JSON.parse(await readFile(accountsPath, 'utf8'))
const browser = await chromium.launch({ channel: 'chrome', headless: !process.env.HEADED })

function observeReviewSpace() {
  const hook = new EventTarget()
  window.__THREE_DEVTOOLS__ = hook
  let scene, camera, track = [], places = [], frames = 0, duplicateFrames = 0
  let minTravelGap = Infinity
  hook.addEventListener('observe', ({ detail }) => {
    if (!detail.isScene) return
    scene = detail
    const afterRender = scene.onAfterRender
    scene.onAfterRender = function (...args) {
      afterRender.apply(this, args)
      camera = args[2]
      if (!track.length || places.length !== 6) return
      const people = track.filter(node => node.visible && node.parent).map(node => ({
        point: world(node),
        radius: 0.52 * node.getWorldScale(node.position.clone()).x,
      }))
      frames++
      for (let i = 0; i < people.length; i++) {
        const a = people[i]
        for (const b of people.slice(i + 1)) {
          minTravelGap = Math.min(minTravelGap,
            Math.hypot(a.point.x - b.point.x, a.point.z - b.point.z) - a.radius - b.radius)
        }
      }
      if (places.some(p => people.filter(actor =>
        Math.hypot(p.x - actor.point.x, p.z - actor.point.z) < 0.04).length > 1)) duplicateFrames++
    }
  })
  const world = mesh => mesh.getWorldPosition(mesh.position.clone())
  window.readReviewSpace = (measure = false) => {
    if (!scene || !camera) return null
    const slots = [], staff = [], solids = [], nodes = [], centers = []
    let overflow = 0, countSigns = 0
    scene.traverseVisible(node => {
      const ref = node.userData.officeRoomObject
      if (ref?.kind === 'approval') {
        const p = world(node), clip = p.clone().project(camera)
        centers.push(p)
        slots.push({ id: ref.id, point: p.toArray(), inFrame: [clip.x, clip.y, clip.z].every(v => Math.abs(v) < 1) })
      }
      if (node.userData.employeeId) {
        const p = world(node)
        nodes.push(node)
        staff.push({ id: node.userData.employeeId, point: p.toArray(), radius: 0.52 * node.getWorldScale(p.clone()).x })
      }
      if (node.name === 'review-approval-overflow') {
        overflow = node.userData.count
        countSigns++
      }
      if (!measure || !node.isMesh) return
      // Markers are drawn on the floor directly below their employee. Only furniture is a solid here.
      for (let parent = node; parent; parent = parent.parent)
        if (parent.userData.employeeId || parent.name === 'room-review-stations') return
      const geo = node.geometry
      if (!geo.boundingBox) geo.computeBoundingBox()
      const box = geo.boundingBox.clone().applyMatrix4(node.matrixWorld)
      if (box.max.y < 0.25 || box.min.y > 1.25) return
      solids.push(box)
    })
    for (const slot of slots) {
      if (!measure) continue
      const [x, , z] = slot.point
      slot.furnitureDistance = Math.min(...solids.map(({ min, max }) => Math.hypot(
        Math.max(min.x - x, x - max.x, 0), Math.max(min.z - z, z - max.z, 0),
      )))
    }
    track = nodes
    places = centers
    return { slots, staff, overflow, countSigns, frames, duplicateFrames, minTravelGap, camera: world(camera).toArray() }
  }
}

async function readApprovals(context) {
  const path = '/api/rooms/' + roomId + '/work-items?group=decisions&kind=approval&limit=50'
  const deadline = Date.now() + 180_000
  let response
  do {
    response = await context.request.get(path, { timeout: 180_000 })
    if (![429, 503].includes(response.status())) break
    const seconds = Number(response.headers()['retry-after']) || 1
    await delay(Math.max(1, seconds) * 1000)
  } while (Date.now() < deadline)
  assert.equal(response.status(), 200)
  const page = await response.json()
  assert.equal(page.total, total)
  assert.equal(page.items.length, total, 'This check covers an overflowing single-page fixture')
  assert.ok(page.items.every(item => item.kind === 'approval'))
  return page.items.map(item => ({ id: item.target_id, agentId: item.assignee?.id }))
}

const gap = (a, b) => Math.hypot(a[0] - b[0], a[2] - b[2])
function seatedExpectations(model, decisions) {
  const staff = new Map(model.staff.map(actor => [actor.id, actor]))
  const firstByAgent = new Map()
  for (const item of decisions.slice(0, 6)) {
    if (staff.has(item.agentId) && !firstByAgent.has(item.agentId)) firstByAgent.set(item.agentId, item.id)
  }
  return [...firstByAgent.entries()].map(([agentId, approvalId]) => {
    const slot = model.slots.find(point => point.id === approvalId)
    return { agentId, approvalId, distance: slot ? gap(staff.get(agentId).point, slot.point) : Infinity }
  })
}

let page
try {
  const context = await loginOfficeContext(browser, { ...fixture, org_id: fixture.org_id ?? fixture.org, app_url: gateway }, 'requester')
  await context.addInitScript(observeReviewSpace)
  page = await context.newPage()
  page.on('pageerror', error => console.warn('Canvas error:', error.message.split('\n')[0]))
  const decisions = await readApprovals(context)
  assert.equal(decisions.length, total)
  assert.ok(decisions.every(d => d.agentId), 'Use approval items assigned to real agents')
  console.log('Authorized approval rows:', decisions.length)
  await page.goto('/office/rooms/' + roomId)
  await page.waitForFunction(() => window.readReviewSpace?.()?.slots.length === 6, null, { timeout: 60_000 })
  console.log('Rendered all six dockets')
  const expectedSlots = decisions.slice(0, 6).map(item => item.id)
  await expect.poll(async () => {
    const model = await page.evaluate(() => window.readReviewSpace())
    const eligible = seatedExpectations(model, decisions)
    return eligible.length > 0 && eligible.every(actor => actor.distance < 0.04)
  }, { timeout: 120_000, message: 'Seated agents with a queue slot must reach their own marker' }).toBe(true)
  const model = await page.evaluate(() => window.readReviewSpace(true))
  const byX = model.slots.slice().sort((a, b) => b.point[0] - a.point[0])
  const landed = seatedExpectations(model, decisions)
  const pairDistances = byX.flatMap((slot, i) => byX.slice(i + 1).map(other => gap(slot.point, other.point)))
  const radius = 0.52 * 1.32 * 1.14 // widest supported Moldy torso
  const assets = await page.evaluate(() => [...new Set(performance.getEntriesByType('resource')
    .map(entry => new URL(entry.name).pathname)
    .filter(path => path.startsWith('/office/assets/') && path.endsWith('.js')))].sort())
  const metrics = {
    source: new URL(gateway).origin, assets, roomId, total, actorsAtMarkers: landed, ...model,
    largestRadius: radius, minCenterSpacing: Math.min(...pairDistances),
    minimumFurnitureClearance: Math.min(...byX.map(slot => slot.furnitureDistance)) - radius,
  }
  await mkdir(output, { recursive: true })
  await writeFile(join(output, 'approval-space.json'), JSON.stringify(metrics, null, 2))
  await page.screenshot({ path: join(output, 'approval-space.png'), animations: 'disabled' })
  assert.deepEqual(byX.map(slot => slot.id), expectedSlots, 'Order must match authorized approval-only rows')
  assert.equal(model.overflow, total - 6)
  assert.equal(model.countSigns, 1)
  assert.ok(model.frames > 0, 'The check must observe actual rendered frames')
  assert.equal(model.duplicateFrames, 0, 'Two employees must never share a marked place')
  assert.ok(model.minTravelGap >= -0.002, 'Moving employee bodies must stay separated')
  assert.equal(new Set(model.staff.map(actor => actor.id)).size, model.staff.length)
  assert.ok(byX.every(slot => slot.inFrame), 'All six places are in the initial camera frustum')
  assert.ok(metrics.minCenterSpacing >= 2 * radius, 'Two broad employees cannot overlap at adjacent slots')
  assert.ok(metrics.minimumFurnitureClearance >= 0, 'Broad body clearance from actual furniture must be nonnegative')
  for (const slot of byX) {
    const occupants = model.staff.filter(actor => gap(actor.point, slot.point) < 0.04)
    const intended = landed.filter(actor => actor.approvalId === slot.id).map(actor => actor.agentId)
    assert.deepEqual(occupants.map(actor => actor.id), intended, 'Only the assigned room employee can occupy a slot')
  }
  const focus = page.getByRole('button', { name: '결재석 보기', exact: true })
  await focus.click()
  await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))))
  const focused = await page.evaluate(() => window.readReviewSpace())
  assert.equal(focused.slots.length, 6)
  assert.notDeepEqual(focused.camera, model.camera, 'Explicit focus must move the camera')
  assert.ok(focused.slots.every(slot => slot.inFrame), 'The approval view must frame all six queue slots')
  metrics.focusedCamera = focused.camera
  await writeFile(join(output, 'approval-space.json'), JSON.stringify(metrics, null, 2))
  await page.screenshot({ path: join(output, 'approval-space-focused.png'), animations: 'disabled' })
  console.log('Passed', byX.length, 'distinct slots,', landed.length, 'actual occupants and overflow', model.overflow)
} catch (error) {
  if (page && !page.isClosed()) {
    await mkdir(output, { recursive: true })
    const scene = await page.evaluate(() => window.readReviewSpace?.()).catch(() => null)
    await writeFile(join(output, 'approval-space-incomplete.json'), JSON.stringify({ scene }, null, 2))
    await page.screenshot({ path: join(output, 'approval-space-incomplete.png'), timeout: 10_000 }).catch(() => {})
  }
  // Playwright request errors include full authentication headers after the first line.
  console.error(String(error.message).split('Call log:')[0].trim())
  process.exitCode = 1
} finally {
  await browser.close()
}
