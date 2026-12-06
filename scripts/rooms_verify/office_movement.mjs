/** Run against the Office Vite server to exercise the same scene geometry and traffic as the canvas. */
import { officeStudioUrl } from './office_studio_url.mjs'
import assert from 'node:assert/strict'
import { mkdirSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { join } from 'node:path'

const { chromium } = createRequire(new URL('../../frontend/package.json', import.meta.url))('@playwright/test')
const [url, output] = process.argv.slice(2)
if (!url || !output) throw Error('Usage: node scripts/rooms_verify/office_movement.mjs <office-dev-url> <output>')
const browser = await chromium.launch()
try {
  const page = await browser.newPage()
  await page.goto(officeStudioUrl(url))
  const { gatherings, passages } = await page.evaluate(async () => {
    const load = path => import(new URL('/office/src/' + path + '.ts', location.href).href)
    const [{ ModelKit }, { createRoom }, { bodyDimensions }, { officeFloor }, nav, { OfficeTraffic }] =
      await Promise.all(['scene/model', 'scene/room', 'characters/moldy/shape', 'scene/office-floor',
        'scene/navigation', 'scene/traffic'].map(load))
    const kit = new ModelKit(), room = createRoom(kit, '디스패처'), floor = officeFloor(room)
    const gatherings = [], passages = []
    try {
      for (const shape of ['mini', 'chubby']) {
        const radius = bodyDimensions(shape).radius
        const people = floor.desks.map((_, i) => ({ id: String(i), radius }))
        const sim = new OfficeTraffic(floor, people)
        for (const line of ['meeting', 'approval']) {
          sim.gather(line)
          for (let released = 0; released <= people.length; released++) {
            if (released && !sim.release()) throw Error('Occupied place failed to release')
            let closest = Infinity, frames = 0
            for (; frames < 1800; frames++) {
              sim.tick(0.04)
              const occupied = new Set()
              for (const [i, member] of sim.members.entries()) {
                const solids = floor.boxes.filter(box => box !== member.occupied?.chair)
                if (!nav.clearPath(member.position, member.position, radius, solids))
                  throw Error('Body crossed furniture: ' + member.id)
                if (member.occupied) {
                  if (occupied.has(member.occupied.id)) throw Error('Place occupied twice')
                  occupied.add(member.occupied.id)
                }
                for (const other of sim.members.slice(i + 1))
                  closest = Math.min(closest, nav.distance(other.position, member.position) - 2 * radius)
              }
              if (sim.members.every(m => m.occupied === m.target && m.phase === 'using')) break
            }
            const places = sim.members.map(m => m.occupied?.id)
            gatherings.push({ shape, line, released, frames, closest, places })
          }
        }
      }
      for (const [shape, slot] of [['mini', 1], ['chubby', 3]]) {
        const radius = bodyDimensions(shape).radius
        for (const door of ['entrance', 'greenhouse']) {
          const sim = new OfficeTraffic(floor, floor.desks.map((_, i) => ({ id: String(i), radius })))
          const actor = sim.members[slot]
          for (const place of [floor.visits[door], floor.desks[slot]]) {
            sim.send(slot, place)
            let crossed = false, frames = 0
            for (; frames < 1800; frames++) {
              sim.tick(0.04)
              const state = sim.doors[door]
              if (Math.abs(actor.position.x - floor.doorways[door].x) < radius &&
                  Math.abs(actor.position.z - floor.doorways[door].z) < 0.9) {
                crossed = true
                if (state.openness < 0.999) throw Error(`Door closed on ${shape} at ${door}`)
              }
              const solids = floor.boxes.filter(box => box !== actor.occupied?.chair)
              if (!nav.clearPath(actor.position, actor.position, radius, solids))
                throw Error(`Furniture crossed by ${shape} at ${door}`)
              if (actor.occupied === place && !state.openness) break
            }
            passages.push({ shape, door, destination: place.id, crossed, frames })
          }
        }
      }
      return { gatherings, passages }
    } finally { room.dispose(); kit.dispose() }
  })
  for (const { frames, closest, released, line, places } of gatherings) {
    assert.ok(frames < 1800, 'All six must reach their assigned destinations')
    assert.ok(closest >= 0, 'Bodies must remain separate')
    for (let i = 0; i < places.length; i++) {
      if (i < released) assert.equal(places[i], 'desk-' + i)
      else if (line === 'approval') assert.equal(places[i], 'approval-' + (i - released))
      else if (i - released < 4) assert.match(places[i], /^meeting-\d+$/)
      else assert.equal(places[i], 'meeting-wait-' + (i - released - 4))
    }
  }
  for (const check of passages) {
    assert.ok(check.crossed, `No threshold crossing for ${check.shape} at ${check.door}`)
    assert.ok(check.frames < 1800, `Did not reach ${check.destination} and close ${check.door}`)
  }
  mkdirSync(output, { recursive: true })
  writeFileSync(join(output, 'movement.json'), JSON.stringify(gatherings, null, 2))
  writeFileSync(join(output, 'scene-roundtrips.json'), JSON.stringify(passages, null, 2))
  console.log('Passed', gatherings.length, 'movement and release checks and', passages.length, 'door passages')
} finally { await browser.close() }
