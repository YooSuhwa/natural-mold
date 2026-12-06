import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, enterOffice, expect, loginOfficeContext, openOfficeDrawer } from './office_live_session.mjs'

const [origin, fixtureFile, output, mode = 'main'] = process.argv.slice(2)
assert.ok(['main', 'video', 'edges', 'cancel', 'remove', 'overflow'].includes(mode))
const record = mode === 'video'
assert.equal(new URL(origin).hostname, '127.0.0.1')
const fixture = { ...JSON.parse(await readFile(fixtureFile, 'utf8')), app_url: origin }
const timeout = { timeout: 55_000 }
await mkdir(output, { recursive: true })
const browser = await chromium.launch({
  channel: 'chromium',
  args: process.platform === 'darwin' ? ['--use-gl=angle', '--use-angle=metal'] : [],
})
let context
let page
let roomPath
let headers
const createdAgents = []
const evidence = {}
try {
  context = await loginOfficeContext(browser, fixture, 'manager', record ? {
    recordVideo: { dir: join(output, 'raw'), size: { width: 1440, height: 900 } },
  } : {})
  const csrf = (await context.cookies()).find(({ name }) => name === 'moldy_csrf')
  assert.ok(csrf)
  headers = { 'X-CSRF-Token': csrf.value }
  const created = await context.request.post('/api/rooms', { headers, data: {} })
  assert.ok(created.ok(), 'Create an isolated approval room')
  const { id: room } = await created.json()
  roomPath = '/api/rooms/' + room
  await expect.poll(async () => (await context.request.get(roomPath)).status(), timeout).toBe(200)
  const agent = fixture.approval_agent_id
  assert.equal((await context.request.post(roomPath + '/agents', {
    headers, data: { agent_id: agent, role: 'member' },
  })).status(), 201)

  page = await context.newPage()
  await page.addInitScript(() => {
    const hook = new EventTarget()
    window.__THREE_DEVTOOLS__ = hook
    hook.addEventListener('observe', ({ detail: scene }) => {
      if (!scene.isScene) return
      scene.onAfterRender = (_renderer, _scene, camera) => {
        const desk = scene.getObjectByName('approval-desk')
        if (!desk) return
        const canvas = document.querySelector('.real-room-canvas canvas')
        window.approvalDeskPoint = () => {
          const point = desk.localToWorld(desk.position.clone().set(0.37, 1.23, 0.15)).project(camera)
          const box = canvas.getBoundingClientRect()
          return { x: box.left + (point.x + 1) / 2 * box.width, y: box.top + (1 - point.y) / 2 * box.height }
        }
      }
    })
  })
  const started = Date.now()
  const canvas = page.locator('.real-room-canvas canvas')
  const actor = page.locator(`[data-office-agent-id="${agent}"]`)
  const modal = page.locator('[data-office-decision="approval"]')
  const shot = name => page.screenshot({ path: join(output, name + '.png') })
  const button = (root, name) => root.getByRole('button', { name, exact: true })
  const check = (key, value) => expect(canvas).toHaveAttribute('data-office-approval-' + key, String(value), timeout)
  const line = async () => JSON.parse((await canvas.getAttribute('data-office-approval-line')) ?? '[]')
  const pause = milliseconds => record ? page.waitForTimeout(milliseconds) : Promise.resolve()

  async function caption(step, title, detail) {
    if (!record) return
    evidence[step] = (Date.now() - started) / 1000
    await page.evaluate(({ title, detail }) => {
      let box = document.getElementById('office-recording-caption')
      if (!box) {
        box = document.createElement('aside')
        box.id = 'office-recording-caption'
        box.style.cssText = 'position:fixed;bottom:22px;left:50%;transform:translateX(-50%);padding:12px 23px;border-radius:12px;min-width:380px;max-width:650px;background:rgba(39,30,24,.94);color:#fff7e8;border:1px solid #6f5b49;text-align:center;font:700 20px/1.35 system-ui;z-index:10000;pointer-events:none'
        document.body.append(box)
      }
      const message = document.createElement('div')
      message.textContent = detail
      message.style.cssText = 'font:500 15px/1.35 system-ui;color:#ecdcc7;margin-top:4px'
      box.replaceChildren(document.createTextNode(title), message)
    }, { title, detail })
  }

  async function command(operation, values, request = context.request) {
    const key = randomUUID()
    const response = await request.post(roomPath + '/commands', {
      headers: { ...headers, Accept: 'text/event-stream' },
      data: { protocolVersion: '1.0', threadId: room, runId: `mctl1:${operation}:${key}`,
        messages: [], tools: [], context: [], state: {},
        forwardedProps: { moldy: { operation, clientRequestId: key, ...values } },
      },
    })
    assert.equal(response.status(), 200, operation)
    const value = (await response.text()).split('\n').filter(row => row.startsWith('data: '))
      .map(row => JSON.parse(row.slice(6))).find(row => row.name === 'moldy.command_receipt')?.value
    assert.equal(value?.status, 'accepted', operation)
    return value
  }

  async function waitForApproval(label) {
    const receipt = await command('room_post', {
      text: label + ' E2E_ROOM_CLOCK_APPROVAL',
      recipientIds: [{ kind: 'agent', id: agent }],
    })
    const [assignmentId] = receipt.assignmentIds
    await expect(actor).toHaveAttribute('data-office-approval-pose', 'raised', timeout)
    const since = Date.now()
    await expect(page.locator('[data-office-wait="approval"]')).toHaveText('승인 요청', timeout)
    const row = page.locator('[data-office-collaboration-kind="approval"][data-office-collaboration-id]')
    await expect(row).toHaveCount(1, timeout)
    const id = await row.getAttribute('data-office-collaboration-id')
    assert.ok(id)
    return { id, assignmentId, since }
  }

  async function approve(target, expectedStamps) {
    const confirm = button(modal, '승인')
    await expect(confirm).toBeEnabled(timeout)
    const submittedAt = Date.now()
    const [decision] = await Promise.all([
      page.waitForResponse(response => response.request().method() === 'POST' &&
        new URL(response.url()).pathname === '/api/approvals/' + target.id + '/decision', timeout),
      confirm.click(timeout),
    ])
    assert.equal(decision.status(), 200)
    const result = await decision.json()
    assert.deepEqual([result.id, result.assignment_id, result.status], [target.id, target.assignmentId, 'approved'])
    await expect(modal).toHaveCount(0, timeout)
    await check('stamps', expectedStamps)
    await check('stamp-mark', true)
    return submittedAt
  }

  async function focusDesk() {
    await openOfficeDrawer(page, 'menu')
    await button(page, '결재석 보기').click(timeout)
    await button(page, '메뉴').click(timeout)
  }

  async function focusActor() {
    await button(page, '전체 보기').click(timeout)
    await actor.click(timeout)
    await expect(page.locator('[data-office-panel="person"]')).toBeVisible(timeout)
  }

  async function verifyEdges() {
    if (mode === 'edges') {
      const reading = await waitForApproval('열린 결재 창 검수')
      await page.locator('[data-office-wait="approval"]').click(timeout)
      await expect(button(modal, '승인')).toBeEnabled(timeout)
      await page.waitForTimeout(10_500)
      await check('slots', 0)
      assert.deepEqual(await line(), [])
      await expect(actor).toHaveAttribute('data-office-approval-pose', 'raised', timeout)
      await approve(reading, 1)
    }
    const observer = await context.newPage()
    await observer.goto('/projects/' + room)
    await expect(observer.getByRole('link', { name: '3D로 보기', exact: true })).toBeVisible(timeout)
    await page.bringToFront()

    async function moving(label) {
      const target = await waitForApproval(label)
      await expect(actor).toHaveAttribute('data-office-approval-pose', 'walking', timeout)
      return target
    }
    async function remoteDecision(target, type) {
      const response = await observer.request.post('/api/approvals/' + target.id + '/decision', {
        headers, data: { decisions: [{ type }] },
      })
      assert.equal(response.status(), 200)
      assert.equal((await response.json()).status, type === 'approve' ? 'approved' : 'rejected')
    }
    async function cleared(stamps) {
      await check('slots', 0)
      await check('line', '[]')
      await check('stamps', stamps)
      await expect(actor).not.toHaveAttribute('data-office-approval-pose', /raised|walking|queued/, timeout)
    }

    if (mode === 'edges') {
      await remoteDecision(await moving('다른 탭 승인 검수'), 'approve')
      await cleared(2)
      await remoteDecision(await moving('다른 탭 거절 검수'), 'reject')
      await cleared(2)
      evidence.edges = { pausedWhileReading: true, otherTabApproved: true, otherTabRejected: true }
    } else if (mode === 'cancel') {
      const canceled = await moving('세 번째 시각 확인')
      await command('room_cancel', { assignmentId: canceled.assignmentId }, observer.request)
      await cleared(0)
      evidence.canceledInTransit = true
    } else {
      await moving('네 번째 시각 확인')
      assert.equal((await observer.request.delete(roomPath + '/agents/' + agent, { headers })).status(), 204)
      await expect(actor).toHaveCount(0, timeout)
      await check('line', '[]')
      await check('slots', 0)
      evidence.removedEmployeeWhileMoving = true
    }
    await observer.close()
  }

  async function verifyOverflow() {
    const templateResponse = await context.request.get('/api/agents/' + agent)
    assert.ok(templateResponse.ok())
    const template = await templateResponse.json()
    const toolIds = template.tools.map(({ id }) => id)
    assert.ok(template.model?.id && toolIds.length && template.middleware_configs.length)
    for (let i = 2; i <= 8; i++) {
      const saved = await context.request.post('/api/agents', {
        headers, data: { name: '결재 검수 ' + i, model_id: template.model.id,
          system_prompt: template.system_prompt, identity_mode: 'fixed', tool_ids: toolIds,
          middleware_configs: template.middleware_configs },
      })
      assert.equal(saved.status(), 201)
      const { id } = await saved.json()
      createdAgents.push(id)
      assert.equal((await context.request.post(roomPath + '/agents', {
        headers, data: { agent_id: id, role: 'member' },
      })).status(), 201)
    }
    await page.reload()
    const labels = page.locator('[data-office-agent-id]')
    await expect(labels).toHaveCount(6, timeout)
    const seated = await labels.evaluateAll(nodes => nodes.map(node => node.dataset.officeAgentId))
    const others = [agent, ...createdAgents].filter(id => !seated.includes(id))
    assert.equal(others.length, 2)
    for (const id of [...seated, ...others]) {
      await command('room_post', { text: '여덟 건 결재 검수 E2E_ROOM_CLOCK_APPROVAL',
        recipientIds: [{ kind: 'agent', id }] })
    }
    // Let the eight real tool runs settle before checking the refreshed room projections.
    await expect.poll(async () => {
      const response = await context.request.get(roomPath + '/work-items?group=decisions&kind=approval&limit=8')
      if ([429, 503].includes(response.status())) return -1
      assert.equal(response.status(), 200)
      return (await response.json()).total
    }, { timeout: 100_000, intervals: [1000, 2000, 3000] }).toBe(8)
    await page.reload()
    const summary = page.locator('[data-office-approval-total]')
    await expect(summary).toHaveAttribute('data-office-approval-total', '8', timeout)
    await expect(summary).toHaveAttribute('data-office-approval-overflow', '2', timeout)
    await check('slots', 6)
    await check('visual-overflow', 2)
    await expect.poll(async () => (await line()).filter(row => row.arrived).length, timeout).toBe(6)
    assert.equal(new Set((await line()).map(row => row.place)).size, 6)
    await focusDesk()
    await shot('04-six-occupied-spots')
    await openOfficeDrawer(page, 'roster')
    await expect(summary.locator('[data-office-collaboration-more]')).toContainText('외 2건', timeout)
    evidence.overflow = { approvals: 8, slots: 6, occupied: 6, overflow: 2 }
  }

  await enterOffice(page, room, origin)
  await expect(page.locator('main[data-office-room-status]')).toHaveAttribute('data-office-room-status', 'ready', timeout)
  await check('slots', 0)
  if (mode !== 'main' && mode !== 'video') {
    if (mode === 'overflow') await verifyOverflow()
    else await verifyEdges()
    await writeFile(join(output, 'approval-' + mode + '.json'), JSON.stringify(evidence, null, 2) + '\n')
  } else {
    await focusActor()
    const first = await waitForApproval('첫 번째 시각 확인')
    await caption('raisedImmediately', '① 바로 승인', '몰디가 있던 자리에서 손을 들고 승인을 요청합니다.')
    await pause(750)
    await shot('01-raised-in-place')
    await page.locator('[data-office-wait="approval"]').click(timeout)
    await expect(button(modal, '승인')).toBeEnabled(timeout)
    await check('slots', 0)
    await check('stamps', 0)
    await caption('immediateDialog', '① 바로 승인', '몰디 위의 승인 요청을 누르면 가운데 결재 창이 열립니다.')
    await pause(850)
    const immediateMs = await approve(first, 1) - first.since
    assert.ok(immediateMs < 10_000)
    assert.deepEqual(await line(), [])
    await check('slots', 0)
    await caption('immediateApproved', '① 승인 완료', '결재 줄에 서지 않고 원래 자리에서 업무를 이어갑니다.')
    await pause(1300)

    if (record) {
      await button(page, '전체 보기').click(timeout)
      await focusActor()
    }
    const second = await waitForApproval('두 번째 시각 확인')
    await caption('delayedRaised', '② 10초 동안 미응답', '같은 자리에서 손을 들고 기다립니다.')
    await check('slots', 0)
    const observation = await page.evaluate(() => {
      const now = performance.now()
      const canvas = document.querySelector('.real-room-canvas canvas')
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          watch.disconnect()
          reject(new Error('The pending employee did not start moving to the approval line'))
        }, 14_000)
        function readLine() {
          const queue = JSON.parse(canvas.dataset.officeApprovalLine || '[]')
          if (!queue.length) return
          clearTimeout(timer)
          watch.disconnect()
          resolve({ delay: performance.now() - now, arrived: queue[0].arrived })
        }
        const watch = new MutationObserver(readLine)
        watch.observe(canvas, { attributes: true, attributeFilter: ['data-office-approval-line'] })
        readLine()
      })
    })
    assert.ok(observation.delay >= 8_700 && observation.delay <= 12_000, JSON.stringify(observation))
    assert.equal(observation.arrived, false)
    await expect(actor).toHaveAttribute('data-office-approval-pose', 'walking', timeout)
    await caption('walking', '② 결재 줄로 이동', '10초가 지나면 서류판을 들고 결재석으로 걸어갑니다.')
    await button(page, '전체 보기').click(timeout)
    await expect.poll(line, timeout).toEqual([expect.objectContaining({
      targetId: second.id, assignmentId: second.assignmentId, arrived: true,
    })])
    await expect(actor).toHaveAttribute('data-office-approval-pose', 'queued', timeout)
    await focusDesk()
    await caption('queued', '② 결재 줄에 도착', '결재석 앞에서 서류판을 들고 기다립니다.')
    await pause(900)
    await shot('02-queued')
    const deskPoint = await page.evaluate(() => window.approvalDeskPoint())
    await page.mouse.click(deskPoint.x, deskPoint.y)
    await expect(button(modal, '승인')).toBeEnabled(timeout)
    await check('stamps', 1)
    await caption('queuedDialog', '② 줄에서 결재', '같은 실제 승인 요청을 열어 승인합니다.')
    await pause(850)
    await approve(second, 2)
    await check('slots', 0)
    assert.deepEqual(await line(), [])
    await caption('queuedApproved', '② 승인 완료', '서버 승인 후 도장이 찍히고 결재 자리가 비워집니다.')
    await pause(1550)
    await shot('03-approved-and-released')
    if (record) {
      const video = page.video()
      await page.close()
      await video.saveAs(join(output, 'approval-flow.webm'))
    }
    evidence.verified = {
      immediateMs, movementAfterMs: Math.round(observation.delay),
      stayedOutOfLineOnImmediateApproval: true, arrivedWithClipboard: true,
      confirmedStamps: 2, occupiedAfterApproval: 0,
    }
    await writeFile(join(output, 'approval-flow.json'), JSON.stringify(evidence, null, 2) + '\n')
  }
} catch (error) {
  await page?.screenshot({ path: join(output, 'failure.png'), timeout: 3000 }).catch(() => {})
  throw error
} finally {
  if (roomPath && headers) await context.request.delete(roomPath, { headers }).catch(() => {})
  for (const id of createdAgents) await context.request.delete('/api/agents/' + id, { headers }).catch(() => {})
  await context?.close()
  await browser.close()
}
