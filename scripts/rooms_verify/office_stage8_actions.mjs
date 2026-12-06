import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, enterOffice, expect, loginOfficeContext, openOfficeDrawer } from './office_live_session.mjs'

const [origin, fixtureDir, output, mode, staffFixture = 'private-fixture.json'] = process.argv.slice(2)
assert.equal(new URL(origin).hostname, '127.0.0.1')
assert.ok(['work', 'staff', 'delivery'].includes(mode), 'Specify work, staff or delivery')
const continuity = JSON.parse(await readFile(join(fixtureDir, 'private-continuity.json'), 'utf8'))
const fixture = JSON.parse(await readFile(join(fixtureDir, staffFixture), 'utf8'))
continuity.app_url = origin
const staff = { ...fixture, org_id: fixture.org, room_id: fixture.room, app_url: origin }
const wait = { timeout: 45_000 }
const results = {}
await mkdir(output, { recursive: true })
const browser = await chromium.launch({ channel: 'chromium', args: ['--use-gl=angle', '--use-angle=metal'] })

const person = (page, id) => page.locator(`[data-office-roster-id="${id}"]`)
const panel = (page, kind) => page.locator(`[data-office-panel="${kind}"]`)
const byName = (surface, name) => surface.getByRole('button', { name, exact: true })
const shot = (page, name) => page.screenshot({ path: join(output, `${name}.png`) })
const writeResponse = (page, path) => page.waitForResponse((response) =>
  new URL(response.url()).pathname === path && response.request().method() === 'POST', wait)

try {
  if (mode === 'work' || mode === 'delivery') {
    const manager = await loginOfficeContext(browser, continuity, 'manager')
    const employee = continuity.free_recipient_agent_id
    let roomId = continuity.room_id
    if (mode === 'delivery') {
      const csrf = (await manager.cookies()).find((cookie) => cookie.name === 'moldy_csrf')
      const headers = { 'X-CSRF-Token': csrf.value }
      const created = await manager.request.post('/api/rooms', { headers, data: {} })
      assert.ok(created.ok(), 'Create a single-requester room for automatic assignment')
      roomId = (await created.json()).id
      assert.ok(roomId)
      await expect.poll(async () => (await manager.request.get(`/api/rooms/${roomId}`)).status(), wait).toBe(200)
      const assigned = await manager.request.post(`/api/rooms/${roomId}/agents`, {
        headers, data: { agent_id: employee, role: 'member' },
      })
      assert.equal(assigned.status(), 201, 'The test room must have one eligible agent')
      const routing = await manager.request.patch(`/api/rooms/${roomId}`, {
        headers, data: { response_mode: 'automatic' },
      })
      assert.ok(routing.ok(), 'The routing fixture must enable automatic assignment')
    }
    const page = await manager.newPage()
    await enterOffice(page, roomId, origin)
    const path = `/api/rooms/${roomId}/commands`
    for (const request of ['direct', 'automatic']) {
      if (request === 'direct') {
        await openOfficeDrawer(page, 'roster')
        await person(page, employee).click(wait)
        await panel(page, 'person').locator('[data-office-person-request]').click(wait)
      } else {
        await openOfficeDrawer(page, 'menu')
        await page.locator('[data-office-reception-request]').click(wait)
      }
      const form = page.locator('.office-room-console')
      const canvas = page.locator('canvas[data-office-courier-deliveries]')
      const drops = Number(await canvas.getAttribute('data-office-courier-drops'))
      const text = `오피스 실행 검수 ${request} ${Date.now()} E2E_ROOM_HANDOFF_STABLE`
      await form.locator('textarea').fill(text)
      const [response] = await Promise.all([writeResponse(page, path), byName(form, '보내기').click(wait)])
      assert.equal(response.status(), 200)
      const command = response.request().postDataJSON().forwardedProps.moldy
      assert.equal(command.operation, 'room_post')
      if (request === 'direct') assert.deepEqual(command.recipientIds, [{ kind: 'agent', id: employee }])
      else assert.equal(command.requestAgent, true)
      await expect(form).toContainText('룸에 보냈어요.', wait)
      if (request === 'direct' || mode === 'delivery') {
        let assignment
        await expect.poll(async () => {
          const snapshot = await manager.request.get(`/api/rooms/${roomId}/snapshot`)
          if ([429, 503].includes(snapshot.status())) return undefined
          assert.equal(snapshot.status(), 200)
          const { messages, assignments } = await snapshot.json()
          const source = messages.find(row => row.body === text)
          assignment = assignments.find(row => row.messageId === source?.id)
          return assignment?.assignee.id
        }, wait).toBe(employee)
        if (mode === 'delivery') {
          await expect(canvas).toHaveAttribute('data-office-courier-assignment', assignment.id, wait)
          await expect(canvas).toHaveAttribute('data-office-courier-drops', String(drops + 1), wait)
          await shot(page, `${request}-drop`)
          await expect(canvas).toHaveAttribute('data-office-courier-phase', 'idle', wait)
          results[`${request}Delivery`] = true
        }
      }
      await shot(page, request)
      results[request] = true
    }
    if (mode === 'work') {
      const requester = await loginOfficeContext(browser, continuity, 'requester')
      const decisions = await requester.newPage()
      await enterOffice(decisions, continuity.room_id, origin)
      await openOfficeDrawer(decisions, 'roster')
      for (const decision of ['question', 'approval']) {
        const isQuestion = decision === 'question'
        const target = isQuestion ? continuity.scripted_recipient_agent_id : continuity.approval_agent_id
        const assignment = isQuestion ? continuity.assignment : continuity.approval_assignment_id
        await person(decisions, target).click(wait)
        await byName(panel(decisions, 'person').locator(`[data-office-assignment-id="${assignment}"]`), '응답하기').click(wait)
        const modal = decisions.locator(`[data-office-decision="${decision}"]`)
        const post = decisions.waitForResponse((response) => response.request().method() === 'POST' &&
          (isQuestion ? new URL(response.url()).pathname === path : /\/api\/approvals\/[^/]+\/decision$/.test(new URL(response.url()).pathname)), wait)
        if (isQuestion) await modal.locator('textarea').fill('간결하고 친근하게 작성해 주세요.')
        await byName(modal, isQuestion ? '보내기' : '승인').click(wait)
        assert.ok((await post).ok())
        await expect(modal).toHaveCount(0, wait)
        await expect(byName(panel(decisions, 'person').locator(`[data-office-assignment-id="${assignment}"]`), '응답하기')).toHaveCount(0, wait)
        await byName(panel(decisions, 'person'), '패널 닫기').click(wait)
        results[decision] = true
      }
    }
  } else {
    const context = await loginOfficeContext(browser, staff, 'manager', process.env.RECORD_OFFICE_ARRIVAL
      ? { recordVideo: { dir: output, size: { width: 1440, height: 900 } } }
      : {})
    const recording = !!process.env.RECORD_OFFICE_ARRIVAL
    const csrf = (await context.cookies()).find((cookie) => cookie.name === 'moldy_csrf')
    const room = await context.request.post('/api/rooms', {
      headers: { 'X-CSRF-Token': csrf.value }, data: {},
    })
    assert.ok(room.ok())
    staff.room_id = (await room.json()).id
    assert.ok(staff.room_id)
    await expect.poll(async () => (await context.request.get(`/api/rooms/${staff.room_id}`)).status(), wait).toBe(200)
    const page = await context.newPage()

    await enterOffice(page, staff.room_id, origin)
    const openStaff = async () => {
      await openOfficeDrawer(page, 'menu')
      await byName(page, '기존 에이전트 초대').click(wait)
    }
    const add = (id) => panel(page, 'add-staff').locator(`[data-office-invite-id="${id}"]`)
    const invite = async (id, kind) => {
      const [response] = await Promise.all([
        writeResponse(page, `/api/rooms/${staff.room_id}/agents`), add(id).click(wait),
      ])
      assert.equal(response.status(), 201)
      await expect(person(page, id)).toHaveCount(1, wait)
      await expect(panel(page, 'new-employee')).toBeVisible(wait)
      const canvas = page.locator('canvas[data-office-arrival-id]')
      await expect(canvas).toHaveAttribute('data-office-arrival-id', id, wait)
      await expect(canvas).toHaveAttribute('data-office-arrival-kind', kind, wait)
      if (kind === 'greenhouse') {
        await expect(canvas).toHaveAttribute('data-office-arrival-phase', 'growing', wait)
        await shot(page, 'greenhouse-emerging')
        // Capture a second frame after the face and sprout grow above the pot.
        await page.waitForTimeout(410)
        await expect(canvas).toHaveAttribute('data-office-arrival-phase', 'growing', { timeout: 250 })
        await shot(page, 'greenhouse-growing')
      }
      await expect(canvas).toHaveAttribute('data-office-arrival-door', 'open', wait)
      if (kind === 'greenhouse') await shot(page, 'greenhouse-door-open')
      await expect(canvas).toHaveAttribute('data-office-arrival-phase', 'seated', wait)
    }
    const decorate = async (id) => {
      await byName(panel(page, 'new-employee'), '지금 꾸미기').click(wait)
      await expect(panel(page, 'wardrobe')).toBeVisible(wait)
      await expect(person(page, id)).toHaveAttribute('aria-expanded', 'true')
      await expect(panel(page, 'wardrobe')).toContainText(await person(page, id).getAttribute('aria-label'))
    }
    const saveAppearance = async (id, preferredShape) => {
      const editor = panel(page, 'wardrobe')
      const body = editor.getByRole('combobox', { name: '체형', exact: true })
      const shape = await body.inputValue() === preferredShape ? 'mini' : preferredShape
      await body.selectOption(shape, wait)
      const path = `/api/rooms/${staff.room_id}/agents/${id}/appearance`
      const [response] = await Promise.all([
        page.waitForResponse((item) => new URL(item.url()).pathname === path && item.request().method() === 'PUT', wait),
        byName(editor, '저장').click(wait),
      ])
      assert.equal(response.status(), 200)
      await expect(editor).toHaveCount(0, wait)
      assert.equal((await (await context.request.get(path)).json()).appearance.shape, shape)
      await panel(page, 'person').locator('[data-office-person-edit]').click(wait)
      await expect(editor.getByRole('combobox', { name: '체형', exact: true })).toHaveValue(shape, wait)
    }
    await openStaff()
    await invite(staff.invite_candidate, 'entrance')
    await shot(page, 'invited')
    await decorate(staff.invite_candidate)
    await saveAppearance(staff.invite_candidate, 'tall')
    await byName(panel(page, 'wardrobe'), '닫기').click(wait)
    results.invite = true
    await openOfficeDrawer(page, 'menu')
    await page.locator('[data-office-greenhouse-builder]').click(wait)
    const name = '오피스 온실 검수 ' + Date.now()
    const builder = panel(page, 'greenhouse-builder')
    await builder.getByLabel('에이전트 이름').fill(name)
    await builder.getByLabel('업무 지침').fill('룸에 들어오는 작업의 핵심 자료를 정리합니다.')
    const membershipPath = `/api/rooms/${staff.room_id}/agents`
    await page.route(url => url.pathname === membershipPath, async (route) => {
      if (route.request().method() === 'POST')
        await route.fulfill({ status: 503, json: { detail: 'Temporary test failure' } })
      else await route.continue()
    })
    const [created, failedInvite] = await Promise.all([
      writeResponse(page, '/api/agents'), writeResponse(page, membershipPath),
      byName(builder, '만들고 입장시키기').click(wait),
    ])
    assert.equal(created.status(), 201)
    assert.equal(failedInvite.status(), 503)
    const id = (await created.json()).id
    assert.ok(id)
    assert.equal(new URL(page.url()).pathname, `/office/rooms/${staff.room_id}`)
    await expect(person(page, id)).toHaveCount(0)
    await expect(panel(page, 'new-employee')).toHaveCount(0)
    const retry = byName(builder, '룸에 다시 추가')
    await expect(retry).toBeEnabled(wait)
    await shot(page, 'created-before-membership')
    await page.unrouteAll({ behavior: 'wait' })
    const [joined] = await Promise.all([writeResponse(page, membershipPath), retry.click(wait)])
    assert.equal(joined.status(), 201)
    assert.equal(joined.request().postDataJSON().agent_id, id)
    const greenhouse = page.locator('canvas[data-office-arrival-id]')
    await expect(greenhouse).toHaveAttribute('data-office-arrival-id', id, wait)
    await expect(greenhouse).toHaveAttribute('data-office-arrival-phase', 'growing', wait)
    await expect.poll(async () => Number(await greenhouse.getAttribute('data-office-arrival-scale')), wait).toBeLessThan(0.45)
    await shot(page, 'greenhouse-emerging')
    await expect.poll(async () => Number(await greenhouse.getAttribute('data-office-arrival-scale')), wait).toBeGreaterThan(0.75)
    await shot(page, 'greenhouse-growing')
    await expect(greenhouse).toHaveAttribute('data-office-arrival-door', 'open', wait)
    await expect(greenhouse).toHaveAttribute('data-office-arrival-phase', 'seated', wait)
    await shot(page, 'greenhouse-door-open')
    await shot(page, 'created-and-added')
    await byName(panel(page, 'new-employee'), '나중에').click(wait)
    await expect(panel(page, 'new-employee')).toHaveCount(0)
    if (await panel(page, 'person').count()) await byName(panel(page, 'person'), '패널 닫기').click(wait)
    await openOfficeDrawer(page, 'roster')
    await person(page, id).click(wait)
    await panel(page, 'person').locator('[data-office-person-edit]').click(wait)
    await expect(panel(page, 'wardrobe')).toContainText(name, wait)
    await saveAppearance(id, 'chubby')
    await shot(page, 'created-wardrobe')
    results.builder = true
    const video = page.video()
    await context.close()
    if (recording && video) await video.saveAs(join(output, 'staff-arrival.webm'))
  }
} finally {
  await writeFile(join(output, 'actions.json'), JSON.stringify(results, null, 2))
  await browser.close()
}
