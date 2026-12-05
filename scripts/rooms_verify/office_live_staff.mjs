/** Existing Rooms invitations and agent-owned outfits through the public Room and Office UIs. */
import assert from 'node:assert/strict'
import { join } from 'node:path'
import { enterOffice, expect, loginOfficeContext } from './office_live_session.mjs'

const timing = { timeout: 45_000 }
const button = (scope, name) => scope.getByRole('button', { name, exact: true })
const actor = (page, id) => page.locator('[data-office-agent-id="' + id + '"]')
const row = (page, id) => page.locator('[data-office-roster-id="' + id + '"]')
const api = (room) => '/api/rooms/' + room
const outfitPath = (room, id) => api(room) + '/agents/' + id + '/appearance'

// An agent's original uncustomized palette is fixed by its ID across releases and rooms.
function expectedDefault(id) {
  let hash = 2166136261
  for (const char of id) hash = Math.imul(hash ^ char.charCodeAt(0), 16777619)
  const seed = hash >>> 0
  const colors = ['#68c9a6', '#74b8ca', '#a9bd76', '#dba877', '#b098ce', '#efa8ad']
  return {
    tint: colors[seed % colors.length], shape: 'normal', top: 'sprout', head: 'none',
    face: 'none', neck: (seed >>> 8) % 3 === 0 ? 'bowtie' : 'none', hand: 'none',
  }
}

async function read(context, path) {
  const response = await context.request.get(path)
  assert.equal(response.status(), 200, 'GET ' + path)
  return response.json()
}

async function submit(page, method, path, control, status) {
  const [response] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === method && new URL(r.url()).pathname === path, timing),
    control.click(),
  ])
  assert.equal(response.status(), status, method + ' ' + path)
  return response
}

async function invite(page, room, id, name) {
  await button(page, '에이전트 초대').click()
  const form = page.getByRole('dialog', { name: '에이전트 초대', exact: true })
  await form.getByLabel('초대할 에이전트 검색', { exact: true }).fill(name)
  await form.locator('input[type=radio][value="' + id + '"]').check()
  const response = await submit(page, 'POST', api(room) + '/agents', button(form, '초대'), 201)
  assert.equal((await response.json()).agent_id, id)
  await expect(form).toHaveCount(0)
  await expect(button(page, name + ' 룸에서 제거')).toBeVisible(timing)
}

async function remove(page, room, id, name) {
  await button(page, name + ' 룸에서 제거').click()
  const form = page.getByRole('alertdialog', { name: '에이전트를 룸에서 제거할까요?', exact: true })
  await submit(page, 'DELETE', api(room) + '/agents/' + id, button(form, '제거'), 204)
  await expect(button(page, name + ' 룸에서 제거')).toHaveCount(0, timing)
}

async function captureFirstLooks(page, ids) {
  // Read the first configuration reported by the rendered actor, before any correction on a subsequent frame.
  await page.addInitScript((ids) => {
    const looks = Object.create(null)
    window.__officeStaffFirstLooks = looks
    const observer = new MutationObserver(() => {
      for (const id of ids) {
        if (Object.hasOwn(looks, id)) continue
        const label = document.querySelector('[data-office-agent-id="' + id + '"][data-office-appearance]')
        if (label) looks[id] = JSON.parse(label.dataset.officeAppearance)
      }
      if (Object.keys(looks).length === ids.length) observer.disconnect()
    })
    observer.observe(document, {
      subtree: true, childList: true, attributes: true, attributeFilter: ['data-office-appearance'],
    })
  }, ids)
}

async function look(page, id) {
  const label = actor(page, id)
  await expect(label).toHaveAttribute('data-office-appearance', /"shape"/, timing)
  return JSON.parse(await label.getAttribute('data-office-appearance'))
}

async function openEditor(page, control, name) {
  await control.click()
  const panel = page.getByRole('region', { name: name + ' 업무', exact: true })
  await button(panel, '몰디 꾸미기').click()
  const dialog = page.getByRole('dialog', { name: name + ' 꾸미기', exact: true })
  await expect(dialog.getByLabel('몸 색', { exact: true })).toBeEnabled(timing)
  return dialog
}

async function assignmentStatus(context, room, id, agent) {
  const result = await read(context, api(room) + '/assignments?active=true')
  const work = result.items.find((item) => item.assignment_id === id)
  assert.equal(work?.assignee.id, agent, 'Expected the original active assignment')
  return work.status
}

async function cleanup(context, fixture, remaining, original) {
  const cookies = await context.cookies(fixture.app_url)
  const token = cookies.find((item) => item.name === 'moldy_csrf')?.value
  assert.ok(token, 'Expected a signed-in fixture for cleanup')
  const headers = { 'X-CSRF-Token': token }
  if (original) {
    const path = outfitPath(fixture.room_id, fixture.active_agent_id)
    const latest = await read(context, path)
    if (JSON.stringify(latest.appearance) !== JSON.stringify(original.appearance)) {
      const response = await context.request.put(path, {
        headers, data: { expected_version: latest.version, appearance: original.appearance },
      })
      assert.equal(response.status(), 200, 'Restore the fixture outfit')
    }
  }
  for (const id of remaining) {
    const response = await context.request.delete(api(fixture.room_id) + '/agents/' + id, { headers })
    assert.ok([204, 404].includes(response.status()), 'Remove the fixture invitation')
  }
}

export async function runOfficeLiveStaff(browser, fixture, output) {
  const manager = await loginOfficeContext(browser, fixture, 'manager')
  const touch = await loginOfficeContext(browser, fixture, 'manager', {
    viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 1,
  })
  manager.setDefaultTimeout(timing.timeout)
  touch.setDefaultTimeout(timing.timeout)
  const room = fixture.room_id
  const sibling = fixture.sibling_room_id
  const working = fixture.active_agent_id
  const saved = fixture.saved_candidate_id
  const fresh = fixture.default_candidate_id
  const names = fixture.agent_names
  const admitted = new Set()
  let original
  let desktop
  let mobile
  try {
    const [existing, established, missing] = await Promise.all([
      read(manager, api(room) + '/participants'),
      read(manager, outfitPath(sibling, saved)),
      read(manager, outfitPath(sibling, fresh)),
    ])
    assert.ok(existing.agents.some((a) => a.agent_id === working))
    assert.ok(existing.agents.every((a) => a.agent_id !== saved && a.agent_id !== fresh))
    assert.ok(established.appearance && established.version > 0)
    assert.equal(missing.appearance, null)
    original = await read(manager, outfitPath(room, working))

    const admin = await manager.newPage()
    const welcome = admin.getByRole('dialog', { name: 'Moldy에 오신 것을 환영합니다', exact: true })
    await admin.addLocatorHandler(welcome, () => button(welcome, '나중에').click())
    await admin.goto('/projects/' + room)
    await admin.getByRole('tab', { name: '참여자', exact: true }).click()
    for (const id of [saved, fresh]) {
      await invite(admin, room, id, names[id])
      admitted.add(id)
    }

    desktop = await manager.newPage()
    mobile = await touch.newPage()
    for (const page of [desktop, mobile]) {
      page.on('pageerror', (error) => console.error('Office staff page error', error.message))
    }
    await Promise.all([captureFirstLooks(desktop, [saved, fresh]), captureFirstLooks(mobile, [saved, fresh])])
    const defaultLook = expectedDefault(fresh)
    const expectedFirst = { [saved]: established.appearance, [fresh]: defaultLook }
    await enterOffice(desktop, room)
    await enterOffice(mobile, sibling)
    for (const page of [desktop, mobile]) {
      await page.bringToFront()
      for (const id of [saved, fresh, working]) {
        await expect(row(page, id)).toBeVisible(timing)
        await expect(actor(page, id)).toHaveText(names[id], timing)
      }
      assert.deepEqual(await look(page, saved), established.appearance)
      assert.deepEqual(await look(page, fresh), defaultLook)
      assert.deepEqual(await page.evaluate(() => ({ ...window.__officeStaffFirstLooks })), expectedFirst)
    }
    const siblingSeat = await actor(mobile, working).getAttribute('data-office-seat')
    assert.ok(siblingSeat !== null && /^[0-5]$/.test(siblingSeat))
    await desktop.bringToFront()
    const status = await assignmentStatus(manager, room, fixture.assignment, working)
    const worker = actor(desktop, working)
    await expect(worker).toHaveAttribute('data-office-work-pose', status, timing)
    const seat = await worker.getAttribute('data-office-seat')
    assert.ok(seat !== null && /^[0-5]$/.test(seat))

    const before = await look(desktop, working)
    const edit = await openEditor(desktop, worker, names[working])
    const shape = before.shape === 'tall' ? 'chubby' : 'tall'
    const hand = before.hand === 'wrench' ? 'pencil' : 'wrench'
    await edit.getByLabel('체형', { exact: true }).selectOption(shape)
    await edit.getByLabel('손 소품', { exact: true }).selectOption(hand)
    const response = await submit(desktop, 'PUT', outfitPath(room, working), button(edit, '저장'), 200)
    const updated = await response.json()
    assert.equal(updated.version, original.version + 1)
    assert.deepEqual(updated.appearance, { ...before, shape, hand })
    await expect(edit).toHaveCount(0)

    await expect.poll(() => look(desktop, working), timing).toEqual(updated.appearance)
    await expect(worker).toHaveAttribute('data-office-seat', seat)
    await expect(worker).toHaveAttribute('data-office-work-pose', status)
    await expect(worker).toHaveAttribute('data-office-hand-visible', String(status !== 'running'))
    // Refocus the already-open second room; the recipient revalidates its own view.
    await mobile.bringToFront()
    await expect.poll(() => look(mobile, working), timing).toEqual(updated.appearance)
    await expect(actor(mobile, working)).toHaveAttribute('data-office-seat', siblingSeat)
    assert.equal(await assignmentStatus(touch, room, fixture.assignment, working), status)

    const reopened = await openEditor(mobile, row(mobile, working), names[working])
    await expect(reopened.getByLabel('체형', { exact: true })).toHaveValue(shape, timing)
    await expect(reopened.getByLabel('손 소품', { exact: true })).toHaveValue(hand, timing)
    await mobile.screenshot({ path: join(output, 'office-live-staff-touch-editor.png') })
    await button(reopened, '취소').click()

    await desktop.bringToFront()
    const heading = desktop.locator('[data-office-panel-title]')
    // Removing another member invalidates the whole roster. Hide private details until
    // the new roster confirms the selected employee, then restore their panel and focus.
    await row(desktop, working).click()
    await expect(heading).toHaveText(names[working] + ' 업무', timing)
    await expect(heading).toBeFocused(timing)
    await Promise.all([
      heading.waitFor({ state: 'detached', ...timing }),
      remove(admin, room, saved, names[saved]),
    ])
    admitted.delete(saved)
    await expect(row(desktop, working)).toBeVisible(timing)
    await expect(row(desktop, saved)).toHaveCount(0, timing)
    await expect(heading).toHaveText(names[working] + ' 업무', timing)
    await expect(heading).toBeFocused(timing)

    // An employee actually removed from the fresh roster cannot regain a panel.
    await row(desktop, fresh).click()
    await expect(heading).toHaveText(names[fresh] + ' 업무', timing)
    await expect(heading).toBeFocused(timing)
    await remove(admin, room, fresh, names[fresh])
    admitted.delete(fresh)
    await expect(row(desktop, fresh)).toHaveCount(0, timing)
    await expect(row(desktop, working)).toBeVisible(timing)
    await expect(heading).toHaveCount(0, timing)
    for (const id of [saved, fresh]) await expect(actor(desktop, id)).toHaveCount(0, timing)
    const persisted = await read(manager, api(room) + '/participants')
    assert.ok(persisted.agents.some((a) => a.agent_id === working))
    assert.ok(persisted.agents.every((a) => a.agent_id !== saved && a.agent_id !== fresh))
    await desktop.screenshot({ path: join(output, 'office-live-staff-active.png') })
    await mobile.bringToFront()
    for (const id of [saved, fresh]) await expect(row(mobile, id)).toBeVisible(timing)
    return {
      invitedThroughParticipants: [saved, fresh], savedFirstAppearance: established.appearance,
      defaultFirstAppearance: defaultLook, removedOnlyFromPrimary: [saved, fresh],
      selection: { restoredWithFocus: working, clearedAfterRemoval: fresh },
      working: { id: working, assignment: fixture.assignment, status, primarySeat: seat,
        siblingSeat, version: updated.version, shape, hand, twoContexts: true, touchWidth: 390 },
    }
  } catch (error) {
    await Promise.allSettled(
      [desktop, mobile].map(async (page, i) => {
        if (!page) return
        const state = await page.evaluate(() => ({
          path: location.pathname, heading: document.querySelector('h1')?.textContent,
          employees: document.querySelectorAll('[data-office-roster-id]').length,
          rendered: document.querySelectorAll('[data-office-agent-id]').length,
          status: document.querySelector('[role=status]')?.textContent,
          editor: [...document.querySelectorAll('dialog[open] select')].map((control) => ({
            name: control.getAttribute('aria-label'), value: control.value,
          })),
        }))
        console.error('Office staff view', i, state)
        await page.screenshot({ path: join(output, 'staff-failure-' + i + '.png'), timeout: 5_000 })
      }),
    )
    throw error
  } finally {
    try {
      await cleanup(manager, fixture, admitted, original)
    } finally {
      await Promise.all([manager.close(), touch.close()])
    }
  }
}
