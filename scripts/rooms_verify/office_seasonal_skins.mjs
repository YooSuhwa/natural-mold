import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, enterOffice, expect, loginOfficeContext, openOfficeDrawer } from './office_live_session.mjs'

const [origin, fixturePath, output] = process.argv.slice(2)
assert.equal(new URL(origin).hostname, '127.0.0.1')
const fixture = { ...JSON.parse(await readFile(fixturePath, 'utf8')), app_url: origin }
const wait = { timeout: 45_000 }
const skins = { default: '기본', christmas: '크리스마스', halloween: '할로윈' }
await mkdir(output, { recursive: true })
const browser = await chromium.launch({
  channel: 'chromium',
  args: process.platform === 'darwin' ? ['--use-gl=angle', '--use-angle=metal'] : ['--use-angle=swiftshader'],
})
const context = await loginOfficeContext(browser, fixture, 'manager')
const csrf = (await context.cookies()).find(({ name }) => name === 'moldy_csrf')
const headers = { 'X-CSRF-Token': csrf.value }
const employees = []
let roomPath
let page

async function observeScene(page) {
  await page.addInitScript(() => {
    const hook = new EventTarget()
    window.__THREE_DEVTOOLS__ = hook
    hook.addEventListener('observe', ({ detail: scene }) => {
      if (!scene.isScene) return
      scene.onAfterRender = (renderer, _scene, camera) => {
        window.officeSeasonalCheck = () => {
          const decorations = []
          const actors = {}
          const canvas = document.querySelector('.real-room-canvas canvas')
          const bounds = canvas.getBoundingClientRect()
          const screenPoint = position => {
            position.project(camera)
            return {
              x: Math.round(bounds.left + (position.x + 1) * bounds.width / 2),
              y: Math.round(bounds.top + (1 - position.y) * bounds.height / 2),
            }
          }
          let showcaseVisible = false
          let showcasePoint
          let weather
          let windowPoint
          const accents = { gifts: 0, wreaths: 0, pumpkins: 0, gardenPumpkins: 0, bats: 0, santa: false, reindeer: false, star: false, plant: false }
          const accentNames = {
            'office-christmas-gift': 'gifts', 'office-christmas-wreath': 'wreaths',
            'office-halloween-pumpkin': 'pumpkins', 'office-halloween-bats': 'bats',
            'office-christmas-santa': 'santa', 'office-christmas-reindeer': 'reindeer',
            'office-christmas-star': 'star', 'office-lounge-corner-plant': 'plant',
          }
          const treeLights = {}
          const tables = {}, outfits = []
          scene.traverseVisible(object => {
            const table = object.name.match(/^office-(christmas|halloween)-table-(meeting|lounge|approvals|reception)$/)
            if (table) {
              const [x, y, z] = table[2] === 'reception' ? [1.5, 1.35, -0.9]
                : table[2] === 'lounge' ? [0, 0.72, 0] : [0, 1.24, 0]
              tables[table[2]] = { skin: table[1], ...screenPoint(object.localToWorld(object.position.clone().set(x, y, z))) }
            }
            if (object.name.startsWith('office-courier-outfit-'))
              outfits.push(object.name.replace('office-courier-outfit-', ''))
            if (object.userData.officeDecoration && /^office-(christmas|halloween)-lounge$/.test(object.name)) {
              decorations.push(object.name)
              const { x, y } = screenPoint(object.localToWorld(object.position.clone().set(0, 0.13, 0)))
              showcaseVisible = document.elementFromPoint(x, y) === canvas
              showcasePoint = screenPoint(object.localToWorld(object.position.clone().set(0, 2.3, 0)))
            }
            const key = object.name === 'office-halloween-pumpkin' && object.parent.name === 'harvest-conservatory'
              ? 'gardenPumpkins' : accentNames[object.name]
            if (key) accents[key] = typeof accents[key] === 'number' ? accents[key] + 1 : true
            if (object.name.startsWith('office-tree-twinkle-'))
              treeLights[object.name] = object.material.emissiveIntensity
            if (object.userData.officeSeat !== undefined) {
              const { officeSeat: seat, officeAppearance: appearance } = object.userData
              actors[object.userData.employeeId] = {
                seat, appearance,
                hat: object.getObjectByName('office-santa-hat')?.visible === true,
                witchHat: object.getObjectByName('office-witch-hat')?.visible === true,
                lead: object.getObjectByName('room-team-lead-armband').visible,
              }
            }
            if (!weather && object.material?.map?.image?.width === 1536) {
              const uniforms = renderer.properties.get(object.material).uniforms
              if (!uniforms?.snowEnabled) return
              weather = {
                snow: uniforms.snowEnabled.value, rain: uniforms.rainEnabled.value,
                time: uniforms.weatherSeconds.value,
              }
              windowPoint = screenPoint(object.getWorldPosition(camera.position.clone()))
            }
          })
          return { decorations, actors, accents, treeLights, tables, outfits, weather, windowPoint, showcasePoint, showcaseVisible,
            camera: camera.position.toArray() }
        }
      }
    })
  })
}
const check = page => page.evaluate(() => window.officeSeasonalCheck?.())
const button = (parent, name) => parent.getByRole('button', { name, exact: true })
const shot = (page, name, options = {}) => page.screenshot({ path: join(output, name + '.png'), ...options })
const menu = page => page.locator('#office-room-menu')
async function closeMenu(page, activate) {
  const toggle = page.locator('[data-office-menu-toggle]')
  await activate(toggle)
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
}
async function choose(page, skin, activate = target => target.click(), after) {
  await openOfficeDrawer(page, 'menu', activate)
  const option = button(menu(page).getByRole('group', { name: '스킨', exact: true }), skins[skin])
  await activate(option)
  await expect(option).toHaveAttribute('aria-pressed', 'true')
  if (after) await after()
  await closeMenu(page, activate)
  await expect.poll(async () => (await check(page))?.decorations, wait)
    .toEqual(skin === 'default' ? [] : ['office-' + skin + '-lounge'])
  if (skin !== 'default') await expect.poll(async () => (await check(page))?.showcaseVisible, wait).toBe(true)
}

async function checkRoomWindows(page, skin, activate = target => target.click()) {
  const room = page.locator('.real-office')
  assert.equal(await room.getAttribute('data-office-skin'), skin === 'default' ? null : skin)
  const chat = room.locator('.office-room-console')
  await expect(chat).toBeVisible(wait)
  const backdrop = await chat.evaluate(el => getComputedStyle(el).backgroundImage)
  const emblem = await chat.locator('.office-chat-toolbar').evaluate(el => getComputedStyle(el, '::before').backgroundImage)
  assert.equal(emblem === 'none', skin === 'default')
  await activate(room.locator('.office-inbox-toggle'))
  const dialog = page.getByRole('dialog', { name: '업무함' })
  await expect(dialog).toBeVisible(wait)
  const header = dialog.locator('.work-inbox-inner > header')
  assert.equal(await header.evaluate(el => getComputedStyle(el).backgroundImage), backdrop)
  assert.equal(await header.locator('h2').evaluate(el => getComputedStyle(el, '::after').backgroundImage), emblem)
  const close = button(dialog, '업무함 닫기')
  const [titleBox, closeBox] = await Promise.all([header.locator('h2').boundingBox(), close.boundingBox()])
  assert.ok(titleBox.x + titleBox.width <= closeBox.x && closeBox.y < titleBox.y + titleBox.height)
  await activate(close)
  await expect(dialog).not.toBeVisible(wait)
  return emblem
}

const drawerWidths = [761, 850, 851, 1024, 1280, 1440, 1680]

async function checkComposerSpace(page) {
  const chat = page.locator('.office-room-console')
  const person = page.locator('[data-office-panel="person"]')
  const roster = page.locator('.real-office-roster[data-directory-open]')
  async function alongside(panel) {
    await expect(panel).toBeVisible(wait)
    await expect(chat).toBeVisible(wait)
    const [sheet, field] = await Promise.all([panel.boundingBox(), chat.boundingBox()])
    const width = page.viewportSize().width
    const status = await page.locator('.office-room-counts').boundingBox()
    assert.ok(status.y + status.height <= sheet.y || status.x + status.width <= sheet.x,
      `work status overlaps drawer at ${width}px`)
    assert.ok(field.x + field.width <= sheet.x - 10, `chat overlaps drawer at ${width}px`)
    assert.ok(field.x >= 0 && field.x + field.width <= width)
    assert.ok(await chat.evaluate(el => el.scrollWidth <= el.clientWidth))
  }
  for (const width of drawerWidths) {
    await page.setViewportSize({ width, height: 900 })
    await openOfficeDrawer(page, 'roster')
    await alongside(roster)
    await page.locator('[data-office-roster-id="' + employees[0] + '"]').click()
    await alongside(person)
    await button(person, '패널 닫기').click()
    await openOfficeDrawer(page, 'menu')
    await alongside(menu(page))
    await closeMenu(page, target => target.click())
  }
}

async function setTime(page, name) {
  await openOfficeDrawer(page, 'menu')
  const settings = menu(page).locator('.real-office-environment summary')
  if (!(await settings.evaluate(summary => summary.parentElement.open))) await settings.click()
  const time = button(menu(page).getByRole('group', { name: '시간대별 조명' }), name)
  await time.click()
  await expect(time).toHaveAttribute('aria-pressed', 'true')
  await closeMenu(page, target => target.click())
}

try {
  const room = await context.request.post('/api/rooms', { headers, data: {} })
  assert.equal(room.status(), 201)
  const id = (await room.json()).id
  roomPath = '/api/rooms/' + id
  await expect.poll(async () => (await context.request.get(roomPath)).status(), wait).toBe(200)
  const reference = await context.request.get('/api/agents/' + fixture.free_recipient_agent_id)
  assert.equal(reference.status(), 200)
  const modelId = (await reference.json()).model.id
  for (const [index, name] of ['기획 몰디', '조사 몰디', '제작 몰디', '검수 몰디', '운영 몰디', '지원 몰디'].entries()) {
    const response = await context.request.post('/api/agents', {
      headers, data: { name, model_id: modelId, identity_mode: 'fixed', system_prompt: '사무실 검수용 직원입니다.' },
    })
    assert.equal(response.status(), 201)
    const { id: employee } = await response.json()
    employees.push(employee)
    assert.equal((await context.request.post(roomPath + '/agents', {
      headers, data: { agent_id: employee, role: 'member' },
    })).status(), 201)
    if (index === 0) {
      assert.equal((await context.request.patch(roomPath + '/agents/' + employee, {
        headers, data: { role: 'member', is_team_lead: true },
      })).status(), 200)
    }
    if (index === 2) {
      const appearance = { tint: '#edb5cb', shape: 'mini', head: 'ribbon', face: 'none', neck: 'none', hand: 'none', top: 'sprout' }
      assert.equal((await context.request.put(roomPath + '/agents/' + employee + '/appearance', {
        headers, data: { appearance, expected_version: 0 },
      })).status(), 200)
    }
  }
  page = await context.newPage()
  await observeScene(page)
  await enterOffice(page, id, origin)
  await expect.poll(async () => Object.keys((await check(page))?.actors ?? {}).length, wait).toBe(6)
  await setTime(page, '점심')
  const original = await check(page)
  assert.equal(original.actors[employees[0]].lead, true)
  assert.equal(original.actors[employees[2]].appearance.head, 'ribbon')
  const normalize = actors => Object.fromEntries(Object.entries(actors).map(([id, { hat, witchHat, ...look }]) => [id, look]))
  const emblems = new Map()
  for (const [period, name] of [['noon', '점심'], ['evening', '저녁']]) {
    await setTime(page, name)
    for (const skin of Object.keys(skins)) {
      await choose(page, skin)
      if (period === 'noon') {
        emblems.set(skin, await checkRoomWindows(page, skin))
        // Hovering a dark toolbar must not switch its text to the light card's ink.
        const toolbar = page.locator('.real-office-tools')
        const ink = await toolbar.evaluate(el => getComputedStyle(el).color)
        for (const tool of await toolbar.getByRole('button').all()) {
          await tool.hover()
          assert.equal(await tool.locator('span').evaluate(el => getComputedStyle(el).color), ink)
        }
        await page.mouse.move(0, 0)
      }
      const state = await check(page)
      assert.deepEqual(state.camera, original.camera)
      assert.deepEqual(normalize(state.actors), normalize(original.actors))
      assert.equal(state.weather.snow, skin === 'christmas')
      assert.equal(state.weather.rain, false)
      assert.equal(state.accents.plant, skin !== 'christmas')
      assert.equal(state.accents.star, skin === 'christmas')
      assert.equal(state.accents.gifts, skin === 'christmas' ? 5 : 0)
      assert.equal(state.accents.pumpkins, skin === 'halloween' ? 3 : 0)
      assert.equal(state.accents.gardenPumpkins, skin === 'halloween' ? 2 : 0)
      assert.deepEqual(state.outfits, [skin])
      assert.deepEqual(Object.keys(state.tables).sort(), skin === 'default' ? [] : ['approvals', 'lounge', 'meeting', 'reception'])
      assert.ok(Object.values(state.tables).every(table => table.skin === skin))
      assert.ok(skin !== 'halloween' || state.accents.bats > 0)
      assert.ok(skin !== 'christmas' || (state.accents.wreaths > 0 && state.accents.santa && state.accents.reindeer))
      assert.equal(state.actors[employees[2]].hat, false)
      assert.equal(state.actors[employees[2]].witchHat, false)
      assert.equal(Object.values(state.actors).some(actor => actor.witchHat), skin === 'halloween')
      assert.ok(Object.values(state.actors).some(actor => actor.hat) === (skin === 'christmas'))
      await shot(page, period + '-' + skin)
      if (period === 'noon') {
        for (const [which, { x, y }] of Object.entries(state.tables)) {
          const [width, height] = which === 'lounge' ? [250, 186] : [320, 214]
          await shot(page, skin + '-table-' + which, {
            clip: { x: Math.max(0, x - width / 2), y: Math.max(0, y - height / 2), width, height },
          })
        }
      }
    }
  }
  assert.equal(new Set(emblems.values()).size, Object.keys(skins).length)
  await page.reload()
  await expect.poll(async () => (await check(page))?.decorations, wait).toEqual(['office-halloween-lounge'])
  await choose(page, 'christmas')
  await setTime(page, '저녁')
  await expect.poll(async () => (await check(page))?.weather?.time, wait).toBeGreaterThan(0)
  const initialLights = (await check(page)).treeLights
  await expect.poll(async () => (await check(page))?.treeLights, wait).not.toEqual(initialLights)
  const treePoint = (await check(page)).showcasePoint
  const treeCrop = { x: treePoint.x - 145, y: treePoint.y - 110, width: 290, height: 240 }
  for (let frame = 0; frame < 16; frame++) {
    const before = (await check(page)).weather.time
    await expect.poll(async () => (await check(page))?.weather?.time, { intervals: [120] }).toBeGreaterThan(before + 0.13)
    await shot(page, 'tree-' + String(frame).padStart(2, '0'), { clip: treeCrop, scale: 'css' })
  }
  const moving = await check(page)
  const crop = { x: moving.windowPoint.x - 105, y: Math.max(0, moving.windowPoint.y - 50), width: 210, height: 100 }
  for (let frame = 0; frame < 12; frame++) {
    const before = (await check(page)).weather.time
    await expect.poll(async () => (await check(page))?.weather?.time, { intervals: [120] }).toBeGreaterThan(before + 0.12)
    await shot(page, 'snow-' + String(frame).padStart(2, '0'), { clip: crop, scale: 'css' })
  }
  await page.emulateMedia({ reducedMotion: 'reduce' })
  const reducedScene = new URL(page.url())
  reducedScene.searchParams.set('view', 'scene')
  await page.goto(reducedScene.href)
  await expect.poll(async () => (await check(page))?.weather?.snow, wait).toBe(true)
  const frozen = (await check(page)).weather.time
  const steadyLights = (await check(page)).treeLights
  assert.equal(Object.keys(steadyLights).length, 3)
  await page.evaluate(() => new Promise(resolve => {
    function frame(count) { if (count) requestAnimationFrame(() => frame(count - 1)); else resolve() }
    frame(15)
  }))
  assert.equal((await check(page)).weather.time, frozen)
  assert.deepEqual((await check(page)).treeLights, steadyLights)
  await shot(page, 'snow-reduced')
  await checkComposerSpace(page)
  await page.close()

  const touch = await loginOfficeContext(browser, fixture, 'manager', {
    viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true,
  })
  page = await touch.newPage()
  await observeScene(page)
  const tap = target => target.tap()
  await enterOffice(page, id, origin, tap)
  await expect.poll(async () => Object.keys((await check(page))?.actors ?? {}).length, wait).toBe(6)
  await choose(page, 'christmas', tap)
  assert.equal(await checkRoomWindows(page, 'christmas', tap), emblems.get('christmas'))
  await shot(page, 'touch-christmas')
  await choose(page, 'halloween', tap, () => shot(page, 'touch-menu'))
  assert.equal(await checkRoomWindows(page, 'halloween', tap), emblems.get('halloween'))
  await shot(page, 'touch-halloween')
  await openOfficeDrawer(page, 'menu', tap)
  await tap(menu(page).locator('[data-office-reception-request]'))
  const console = page.locator('.office-room-console')
  await expect(console.getByRole('textbox', { name: '룸 메시지' })).toBeFocused(wait)
  await openOfficeDrawer(page, 'roster', tap)
  await tap(page.locator('[data-office-roster-id="' + employees[0] + '"]'))
  await expect(page.locator('[data-office-panel="person"] [data-office-role="lead"]')).toBeVisible(wait)
  const person = page.locator('[data-office-panel="person"]')
  const title = person.locator('[data-office-panel-title]')
  assert.equal(await title.evaluate(el => getComputedStyle(el, '::after').backgroundImage), emblems.get('halloween'))
  await expect(console).not.toBeVisible(wait)
  await shot(page, 'touch-halloween-card')
  await page.reload()
  await choose(page, 'default', tap)
  assert.equal(await checkRoomWindows(page, 'default', tap), emblems.get('default'))
  await shot(page, 'touch-default')
  await touch.close()
  await writeFile(join(output, 'result.json'), JSON.stringify({
    desktop: { skins: Object.keys(skins), periods: ['noon', 'evening'], sameCamera: true, seats: 6, composerClearAt: drawerWidths,
      savedRibbonPreserved: true, temporaryHatsRemoved: true, teamLeadPreserved: true,
      reloadRestoredSkin: true, windowSnowAdvanced: true, reducedMotionFrozeSnow: true,
      cornerPlantSwappedAndRestored: true, seasonalTrimVisible: true, treeLightsTwinkled: true, reducedMotionSteadyLights: true },
    touch: { viewport: [390, 844], switchedAllSkins: true, receptionOpenedComposer: true, rosterOpenedTeamLeadCard: true },
  }, null, 2) + '\n')
} catch (error) {
  await page?.screenshot({ path: join(output, 'failure.png'), timeout: 2500 }).catch(() => {})
  throw error
} finally {
  if (roomPath) await context.request.delete(roomPath, { headers }).catch(() => {})
  for (const id of employees) await context.request.delete('/api/agents/' + id, { headers }).catch(() => {})
  await browser.close()
}
