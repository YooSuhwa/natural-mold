import assert from 'node:assert/strict'
import { execFile } from 'node:child_process'
import { randomUUID, createHash } from 'node:crypto'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'
import { chromium, enterOffice, expect, loginOfficeContext, openOfficeDrawer } from './office_live_session.mjs'

const [origin, fixturePath, output, mode = 'desktop'] = process.argv.slice(2)
assert.equal(new URL(origin).hostname, '127.0.0.1')
assert.ok(['desktop', 'touch', 'decisions', 'decisions-touch', 'furniture', 'files', 'approval', 'access', 'roles'].includes(mode))
const fixture = { ...JSON.parse(await readFile(fixturePath, 'utf8')), app_url: origin }
const touch = mode === 'touch' || mode === 'decisions-touch'
const viewport = touch ? { width: 390, height: 844 } : { width: 1440, height: 900 }
const openingViewport = mode === 'decisions-touch' ? { width: 1440, height: 900 } : viewport
const wait = { timeout: 60_000 }
const browser = await chromium.launch({
  channel: 'chromium', args: process.platform === 'darwin' ? ['--use-gl=angle', '--use-angle=metal'] : [],
})
await mkdir(output, { recursive: true })
const context = await loginOfficeContext(browser, fixture, 'manager', { viewport: openingViewport, hasTouch: touch, isMobile: touch })
const csrf = (await context.cookies()).find(({ name }) => name === 'moldy_csrf')
const headers = { 'X-CSRF-Token': csrf.value }
const agents = []
const report = { viewport }
let roomPath, siblingPath, page, peerPolicyAgent
const runFile = promisify(execFile)
const changePeerPolicy = (agent, action) => runFile(fileURLToPath(new URL('../../backend/.venv/bin/python', import.meta.url)), [
  fileURLToPath(new URL('./office_peer_policy_fixture.py', import.meta.url)),
  join(dirname(fixturePath), 'environment.json'), fixture.tenant_id, agent, action,
])
try {
  const agentTemplate = await context.request.get('/api/agents/' + fixture.free_recipient_agent_id)
  const model = (await agentTemplate.json()).model.id
  const assignedAgent = await context.request.get('/api/agents/' + fixture.approval_agent_id)
  const tool = (await assignedAgent.json()).tools[0]
  const room = await context.request.post('/api/rooms', { headers, data: {} })
  assert.equal(room.status(), 201)
  const id = (await room.json()).id
  roomPath = '/api/rooms/' + id
  await expect.poll(async () => (await context.request.get(roomPath)).status(), wait).toBe(200)
  if (mode === 'desktop' || mode === 'touch') assert.equal((await context.request.patch(roomPath, {
    headers, data: { response_mode: 'automatic' },
  })).status(), 200)

  async function createEmployee(name, description, options = {}) {
    const response = await context.request.post('/api/agents', {
      headers, data: { name, description, model_id: model, identity_mode: 'fixed',
        system_prompt: '기획팀 요청을 정리하고 필요한 내용을 사용자에게 확인하세요.', ...options },
    })
    assert.equal(response.status(), 201)
    const who = await response.json()
    agents.push(who.id)
    assert.equal((await context.request.post(roomPath + '/agents', {
      headers, data: { agent_id: who.id, role: 'member' },
    })).status(), 201)
    return who.id
  }

  const first = await createEmployee('기획 몰디', '회의 자료와 업무 요청을 정리해요.', {
    tool_ids: tool && mode !== 'decisions-touch' ? [tool.id] : [],
  })
  page = await context.newPage()
  if (process.env.OFFICE_CONTROLS_DEBUG) {
    page.on('response', response => {
      const url = new URL(response.url())
      if (url.pathname.startsWith(roomPath + '/') &&
          (response.status() >= 400 || /\/(commands|assignments|history|files)(\/|$)/.test(url.pathname)))
        process.stderr.write(`${response.request().method()} ${url.pathname.replaceAll(/[\da-f]{8}-[\da-f-]{27}/gi, '<id>')} ${response.status()}\n`)
    })
  }
  if (['furniture', 'files', 'approval'].includes(mode)) await page.addInitScript(() => {
    const hook = new EventTarget()
    window.__THREE_DEVTOOLS__ = hook
    hook.addEventListener('observe', ({ detail: scene }) => {
      if (!scene.isScene) return
      scene.onAfterRender = (_renderer, _scene, camera) => {
        window.officeFixturePoint = (name, offset) => {
          const object = scene.getObjectByName(name)
          if (!object) return null
          const point = object.localToWorld(object.position.clone().fromArray(offset)).project(camera)
          const box = document.querySelector('.real-room-canvas canvas').getBoundingClientRect()
          return { x: box.left + (point.x + 1) * box.width / 2, y: box.top + (1 - point.y) * box.height / 2 }
        }
      }
    })
  })
  if (touch) {
    const cdp = await context.newCDPSession(page)
    await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 })
  }
  const activate = target => touch ? target.tap(wait) : target.click(wait)
  const button = (root, label) => root.getByRole('button', { name: label, exact: true })
  const actor = id => page.locator(`[data-office-agent-id="${id}"]`)
  const roster = id => page.locator(`[data-office-roster-id="${id}"]`)
  const card = page.locator('[data-office-panel="person"]')
  const console = page.locator('.office-room-console')
  const input = console.getByRole('textbox', { name: '룸 메시지' })
  const news = page.locator('[data-office-news]')
  const decision = page.locator('dialog.office-decision')
  const shot = filename => page.screenshot({ path: join(output, filename + '.png') })

  async function setLead(agent, value) {
    const response = await context.request.patch(roomPath + '/agents/' + agent, {
      headers, data: { role: 'member', is_team_lead: value },
    })
    assert.equal(response.status(), 200)
    assert.equal((await response.json()).is_team_lead ?? false, value)
  }

  async function send(text, options = {}) {
    await input.fill(text)
    await expect(input).toHaveValue(text, wait)
    await expect(button(console, '보내기')).toBeEnabled(wait)
    const [response] = await Promise.all([
      page.waitForResponse((row) => new URL(row.url()).pathname === roomPath + '/commands' && row.request().method() === 'POST', wait),
      activate(button(console, '보내기')),
    ])
    assert.equal(response.status(), 200)
    const original = response.request().postDataJSON()
    const command = original.forwardedProps.moldy
    assert.equal(command.operation, 'room_post')
    assert.equal(Boolean(command.requestAgent), Boolean(options.auto))
    assert.deepEqual(command.recipientIds ?? [], options.agent ? [{ id: options.agent, kind: 'agent' }] : [])
    await expect(console.getByRole('status')).toHaveText('룸에 보냈어요.', wait)
    return text
  }

  async function readReceipt(response) {
    const item = (await response.text()).split('\n').filter(row => row.startsWith('data: '))
      .map(row => JSON.parse(row.slice(6))).find(row => row.name === 'moldy.command_receipt')
    assert.equal(item?.value.status, 'accepted')
    return item.value
  }

  async function command(operation, fields) {
    const key = randomUUID()
    const response = await context.request.post(roomPath + '/commands', {
      headers: { ...headers, Accept: 'text/event-stream' },
      data: { threadId: id, runId: 'mctl1:' + operation + ':' + key, protocolVersion: '1.0',
        messages: [], tools: [], context: [], state: {},
        forwardedProps: { moldy: { operation, clientRequestId: key, ...fields } } },
    })
    assert.equal(response.status(), 200)
    return readReceipt(response)
  }

  await enterOffice(page, id, origin, activate)
  await expect(page.locator('main[data-office-room-status]')).toHaveAttribute('data-office-room-status', 'ready', wait)
  await expect(page.locator('.real-room-canvas canvas')).toBeVisible(wait)
  await expect(input).toBeVisible(wait)
  if (touch) assert.equal(await page.evaluate(() => navigator.maxTouchPoints > 0), true)
  if (mode === 'touch') assert.equal(await page.evaluate(() => document.documentElement.clientWidth), 390)

  if (mode === 'decisions' || touch) {
    async function question(employee, marker, answer, { hasOptions = false } = {}) {
      await activate(actor(employee))
      await activate(button(card, '대화 열기'))
      await send(marker, { agent: employee })
      const badge = page.locator('[data-office-wait="question"]')
      await expect(badge).toBeVisible(wait)
      const capture = hasOptions && answer === 'text' ? 'custom-option-text' : answer
      await shot('question-bubble-' + capture)
      if (mode === 'decisions-touch') {
        await badge.click(wait)
        await expect(decision.getByRole('radio', { name: 'Private Room outline' })).toBeVisible(wait)
        await page.setViewportSize(viewport)
        assert.equal(await page.evaluate(() => document.documentElement.clientWidth), 390)
      } else {
        await activate(badge)
      }
      if (hasOptions) {
        const radio = decision.getByRole('radio', { name: 'Private Room outline' })
        await expect(radio).toBeVisible(wait)
        await activate(radio)
        await expect(radio).toBeChecked()
      }
      const customAnswer = '팀에게 공유할 수 있게 담백하게 써 주세요.'
      if (answer === 'text') {
        const textarea = decision.getByRole('textbox', { name: hasOptions ? '또는 직접 입력' : '답변', exact: true })
        await expect(textarea).toBeEditable(wait)
        await textarea.fill(customAnswer)
        if (hasOptions) await expect(decision.getByRole('radio', { name: 'Private Room outline' })).not.toBeChecked()
      }
      const rect = await decision.boundingBox()
      assert.ok(Math.abs(rect.x + rect.width / 2 - viewport.width / 2) < 4)
      await shot('question-' + capture)
      await expect(button(decision, '보내기')).toBeEnabled(wait)
      const [response] = await Promise.all([
        page.waitForResponse((row) => new URL(row.url()).pathname === roomPath + '/commands'
          && row.request().postDataJSON()?.forwardedProps?.moldy?.operation === 'room_answer', wait),
        activate(button(decision, '보내기')),
      ])
      assert.equal(response.status(), 200)
      const command = response.request().postDataJSON().forwardedProps.moldy
      assert.deepEqual(command.answer, answer === 'text' ? { kind: 'text', text: customAnswer } : { kind: 'option', optionIndex: 0 })
      await expect(badge).toHaveCount(0, wait)
      await expect(decision).toHaveCount(0, wait)
      if (hasOptions && answer === 'text') await expect.poll(async () => {
        const snapshot = await context.request.get(`${roomPath}/assignments/${command.assignmentId}/snapshot`)
        if ([429, 503].includes(snapshot.status())) return undefined
        assert.equal(snapshot.status(), 200)
        return (await snapshot.json()).assignments.find(row => row.id === command.assignmentId)?.status
      }, wait).toBe('completed')
    }
    const optionPrompt = '자료 형식을 정해 주세요. E2E_ASK_USER_ROOM_OPTION'
    if (mode === 'decisions-touch') {
      await question(first, optionPrompt, 'text', { hasOptions: true })
      report.questions = ['custom-option-text']
    } else {
      const writer = await createEmployee('초안 몰디', '문서에 쓸 표현을 확인해요.')
      const reviewer = await createEmployee('검토 몰디', '팀에서 공유할 자료를 검토해요.')
      await question(first, optionPrompt, 'option', { hasOptions: true })
      await question(reviewer, optionPrompt, 'text', { hasOptions: true })
      await question(writer, '초안에 쓸 말투를 확인해 주세요. E2E_ASK_USER_TEXT', 'text')
      for (const employee of [writer, reviewer]) {
        assert.equal((await context.request.delete(roomPath + '/agents/' + employee, { headers })).status(), 204)
        await expect(actor(employee)).toHaveCount(0, wait)
      }
      report.questions = ['option', 'custom-option-text', 'text']
    }
  }

  if (['furniture', 'files', 'approval'].includes(mode)) {
    async function place(viewName, modelName, offset) {
      await openOfficeDrawer(page, 'menu', activate)
      await activate(button(page, viewName))
      await activate(button(page, '메뉴'))
      await page.waitForTimeout(950)
      const point = await page.evaluate(([name, at]) => window.officeFixturePoint(name, at), [modelName, offset])
      assert.ok(point)
      const target = await page.evaluate(({ x, y }) => document.elementFromPoint(x, y)?.tagName, point)
      assert.equal(target, 'CANVAS', `${modelName} at ${JSON.stringify(point)}`)
      await page.mouse.click(point.x, point.y)
    }

    const collaboration = page.locator('[data-office-collaboration-heading]')
    if (mode === 'furniture') {
      const second = await createEmployee('검토 몰디', '동료 요청과 운영 문서를 검토해요.')
      await expect(actor(second)).toHaveCount(1, wait)
      const peer = await command('room_post', { text: '동료에게 자료를 확인해 주세요. E2E_ROOM_PEER_DELEGATE ' + second + ' ALPHA',
        recipientIds: [{ kind: 'agent', id: first }] })
      const boardRow = page.locator('[data-office-collaboration-kind="board"][data-office-collaboration-id]').first()
      await expect(boardRow).toContainText('회신 도착', wait)
      await place('화이트보드 보기', 'peer-meeting-board-face', [0, 0, 0])
      await expect(collaboration.or(boardRow.filter({ visible: true })).first()).toBeVisible(wait)
      if (!await collaboration.isVisible()) await activate(boardRow)
      await expect(collaboration).toBeVisible(wait)
      await shot('whiteboard')
      await activate(page.locator('[data-office-collaboration-open]'))
      await page.waitForURL(url => url.pathname === '/projects/' + id && url.searchParams.get('msg') === peer.messageId, { ...wait, waitUntil: 'commit' })
      report.whiteboard = { originalThread: true }
    }

    if (mode === 'files') {
      const contents = '이 파일은 실제 룸 서가 검수용 1판입니다.'
      const uploaded = await context.request.post(roomPath + '/files', {
        headers: { ...headers, 'X-Client-Request-Id': randomUUID(), 'Content-Type': 'text/plain',
          'X-Room-Filename': encodeURIComponent('기획-검토-기록.txt') },
        data: Buffer.from(contents),
      })
      assert.equal(uploaded.status(), 201)
      const file = await uploaded.json()
      const publishedRow = page.locator('[data-office-collaboration-kind="published"][data-office-collaboration-id]').first()
      await expect(publishedRow).toBeAttached(wait)
      await place('서가 보기', 'bookcase-volume-0-0', [0, 0, 0])
      await expect(collaboration).toBeVisible(wait)
      await shot('bookshelf')
      await activate(page.locator('[data-office-collaboration-open]'))
      await page.waitForURL(url => url.pathname === '/projects/' + id && url.searchParams.get('panel') === 'file:' + file.id, wait)
      const preview = await context.request.get(roomPath + '/files/' + file.id + '/preview')
      assert.equal(preview.status(), 200)
      assert.equal(createHash('sha256').update(await preview.body()).digest('hex'), file.sha256)
      report.bookshelf = { originalFileVersion: true }
    }

    if (mode === 'approval') {
      const second = await createEmployee('검토 몰디', '운영 문서의 변경을 검토해요.')
      await changePeerPolicy(second, 'install')
      peerPolicyAgent = second
      const approval = await command('room_post', { text: '내부 초안을 검토해 달라고 요청하세요. E2E_ROOM_PEER_DELEGATE ' + second + ' ALPHA',
        recipientIds: [{ kind: 'agent', id: first }] })
      const badge = page.locator('[data-office-wait="approval"]')
      await expect(badge).toBeVisible(wait)
      await place('결재석 보기', 'approval-desk', [0.37, 1.23, 0.15])
      await expect(decision.getByText('동료에게 질문', { exact: true })).toBeVisible(wait)
      await shot('approval')
      const [answer] = await Promise.all([
        page.waitForResponse(row => row.request().method() === 'POST' && /\/api\/approvals\/.+\/decision$/.test(new URL(row.url()).pathname), wait),
        activate(button(decision, '거부')),
      ])
      assert.equal(answer.status(), 200)
      const result = await answer.json()
      assert.equal(result.status, 'rejected')
      assert.equal(result.assignment_id, approval.assignmentIds[0])
      report.approval = { desk: true, tool: 'ask_room_agent', rejected: true }

      const clock = await command('room_post', { text: '현재 시각을 알려 주세요. E2E_ROOM_CLOCK_APPROVAL',
        recipientIds: [{ kind: 'agent', id: first }] })
      const clockId = clock.assignmentIds[0]
      await expect.poll(async () => {
        const receipt = await context.request.get(`${roomPath}/assignments/${clockId}/snapshot`)
        if ([429, 503].includes(receipt.status())) return undefined
        assert.equal(receipt.status(), 200)
        const { items, assignments } = await receipt.json()
        assert.ok(!items.some(row => row.kind === 'wait' && row.waitReason === 'approval'))
        return assignments.find(row => row.id === clockId)?.status
      }, wait).toBe('completed')
      report.approval.clockCompletedWithoutWait = true
    }
  }

  if (mode === 'desktop' || mode === 'touch') {
    await expect(page.locator('[data-office-status-counts]')).toContainText('일하는 중', wait)
    await shot('overview')
    await activate(actor(first))
    await expect(card.getByRole('heading', { name: '기획 몰디' })).toBeVisible(wait)
    if (touch) await expect(console).not.toBeVisible(wait)
    await expect(card).toContainText('회의 자료와 업무 요청을 정리해요.')
    await expect(card.getByText('연결된 도구', { exact: true })).toBeVisible(wait)
    if (tool) await expect(card.locator('.office-staff-tools')).toContainText(tool.name)
    await shot('employee-card')
    await activate(card.getByRole('tab', { name: '일지', exact: true }))
    await expect(card.locator('[role="tabpanel"]')).toContainText('실행 일지')
    await shot('employee-log')
    await activate(button(card, '패널 닫기'))
    await expect(actor(first)).toBeFocused(wait)
    await openOfficeDrawer(page, 'roster', activate)
    await activate(roster(first))
    await expect(card.getByRole('heading', { name: '기획 몰디' })).toBeVisible(wait)
    await activate(button(card, '패널 닫기'))
    if (await page.locator('[data-office-directory-toggle]').getAttribute('aria-expanded') === 'true')
      await activate(page.locator('[data-office-directory-toggle]'))

    await send('팀 전체에게 공유할 일정입니다.')
    await activate(news.locator('.office-news-title'))
    await expect(news).toContainText('팀 전체에게 공유할 일정입니다.', wait)
    await shot('office-news')
    await activate(button(news, '원본'))
    const original = news.locator('details').filter({ hasText: '팀 전체에게 공유할 일정입니다.' })
    await expect(original.locator('summary')).toContainText('message.posted', wait)
    await activate(original.locator('summary'))
    await expect(original.locator('pre')).toBeVisible(wait)
    await expect(original.locator('pre')).toContainText('팀 전체에게 공유할 일정입니다.', wait)
    await shot('office-news-original')
    await activate(news.locator('.office-news-title'))
    await activate(button(console, '이전 대화 보기'))
    const history = page.locator('[data-office-chat-history]')
    await expect(history).toContainText('팀 전체에게 공유할 일정입니다.', wait)
    await expect(history.getByLabel('확인한 대화 중 위치')).toHaveText(/^1\/\d+$/)
    await shot('room-history')
    await activate(button(console, '다음 대화 보기'))
    await expect(history).toHaveCount(0)
    await input.fill('@기획')
    await activate(button(console, '@기획 몰디'))
    await send('자료를 정리해 주세요. E2E_ROOM_HANDOFF_STABLE', { agent: first })

    await openOfficeDrawer(page, 'menu', activate)
    await activate(page.locator('[data-office-reception-request]'))
    await expect(button(console, '자동 배정')).toHaveAttribute('aria-pressed', 'true')
    const automaticText = await send('회의 안건 검토를 맡겨 주세요.', { auto: true })
    await expect.poll(async () => {
      const snapshot = await context.request.get(roomPath + '/snapshot')
      if ([429, 503].includes(snapshot.status())) return undefined
      assert.equal(snapshot.status(), 200)
      const { messages, assignments } = await snapshot.json()
      const posted = messages.find(row => row.body === automaticText && row.workRequest === true)
      return assignments.find(row => row.messageId === posted?.id)?.assignee.id
    }, wait).toBe(first)
    await shot('inline-auto-request')

    await activate(news.locator('.office-news-title'))
    await activate(button(news, '원본'))
    const requestEvent = news.locator('details').filter({ hasText: automaticText })
    await activate(requestEvent.locator('summary'))
    await expect(requestEvent.locator('pre')).toBeVisible(wait)
    await expect(requestEvent.locator('pre')).toContainText('"workRequest": true', wait)
    await activate(news.locator('.office-news-title'))

    const second = await createEmployee('기록 몰디', '룸 작업의 결과를 기록해요.')
    await expect(actor(second)).toHaveCount(1, wait)
    await expect(actor(first)).not.toHaveAttribute('data-office-team-lead', 'true')
    await setLead(first, true)
    await expect(actor(first)).toHaveAttribute('data-office-team-lead', 'true', wait)
    await openOfficeDrawer(page, 'roster', activate)
    await expect(roster(first).locator('[data-office-role="lead"]')).toBeVisible(wait)
    await shot('staff-list')
    await activate(roster(first))
    await expect(card.locator('[data-office-role="lead"]')).toBeVisible(wait)
    await shot('team-lead')
    await setLead(second, true)
    await expect(actor(first)).not.toHaveAttribute('data-office-team-lead', 'true', wait)
    await expect(actor(second)).toHaveAttribute('data-office-team-lead', 'true', wait)
    await expect(card.locator('[data-office-role="lead"]')).toHaveCount(0, wait)
    await setLead(second, false)
    await expect(actor(second)).not.toHaveAttribute('data-office-team-lead', 'true', wait)
    report.office = { publicMessage: true, history: true, mention: true, automaticRequest: true, roleTransitions: 3 }
  }

  if (mode === 'access') {
    const employee = actor(first)
    await employee.press('Enter')
    const heading = card.getByRole('heading', { name: '기획 몰디' })
    await expect(heading).toBeFocused(wait)
    await card.getByRole('tab', { name: '지금', exact: true }).press('ArrowRight')
    await expect(card.getByRole('tab', { name: '일지', exact: true })).toBeFocused(wait)
    await card.getByRole('tab', { name: '일지', exact: true }).press('Escape')
    await expect(employee).toBeFocused(wait)
    await page.locator('[data-office-menu-toggle]').press('Enter')
    await page.getByRole('link', { name: '명단만 보기', exact: true }).press('Enter')
    await expect(page.locator('main')).not.toHaveAttribute('data-office-scene', 'on', wait)
    await expect(page.locator('.real-room-canvas canvas')).toHaveCount(0, wait)
    await roster(first).press('Enter')
    await expect(heading).toBeVisible(wait)
    await button(card, '대화 열기').press('Enter')
    await expect(input).toBeFocused(wait)
    await shot('keyboard-list-composer')
    await input.fill('명단에서 키보드로 업무를 요청합니다. E2E_ROOM_HANDOFF_STABLE')
    const [posted] = await Promise.all([
      page.waitForResponse(row => row.request().method() === 'POST' && new URL(row.url()).pathname === roomPath + '/commands', wait),
      input.press('Enter'),
    ])
    assert.equal(posted.status(), 200)
    assert.deepEqual(posted.request().postDataJSON().forwardedProps.moldy.recipientIds, [{ kind: 'agent', id: first }])
    report.access = { keyboardTabs: true, focusRestoration: true, listModeCommand: true }
  }
  if (mode === 'roles') {
    await setLead(first, true)
    await expect(actor(first)).toHaveAttribute('data-office-team-lead', 'true', wait)
    await activate(actor(first))
    await activate(button(card, '몰디 꾸미기'))
    const editor = page.locator('[data-office-panel="wardrobe"]')
    const shape = editor.getByRole('combobox', { name: '체형', exact: true })
    await expect(shape).toBeVisible(wait)
    const nextShape = await shape.inputValue() === 'mini' ? 'normal' : 'mini'
    await shape.selectOption(nextShape, wait)
    const path = roomPath + '/agents/' + first + '/appearance'
    const [saved] = await Promise.all([
      page.waitForResponse(row => row.request().method() === 'PUT' && new URL(row.url()).pathname === path, wait),
      activate(button(editor, '저장')),
    ])
    assert.equal(saved.status(), 200)
    const appearance = await saved.json()
    assert.equal(appearance.appearance.shape, nextShape)
    await expect(editor).toHaveCount(0, wait)
    await expect(card.locator('[data-office-role="lead"]')).toBeVisible(wait)

    const sibling = await context.request.post('/api/rooms', { headers, data: {} })
    assert.equal(sibling.status(), 201)
    const siblingId = (await sibling.json()).id
    siblingPath = '/api/rooms/' + siblingId
    await expect.poll(async () => (await context.request.get(siblingPath)).status(), wait).toBe(200)
    assert.equal((await context.request.post(siblingPath + '/agents', {
      headers, data: { agent_id: first, role: 'member' },
    })).status(), 201)
    await enterOffice(page, siblingId, origin)
    await expect(actor(first)).toBeVisible(wait)
    await expect(actor(first)).not.toHaveAttribute('data-office-team-lead', 'true')
    await activate(actor(first))
    await expect(card.locator('[data-office-role="lead"]')).toHaveCount(0)
    await activate(button(card, '몰디 꾸미기'))
    await expect(shape).toHaveValue(nextShape, wait)
    await enterOffice(page, id, origin)
    await expect(actor(first)).toHaveAttribute('data-office-team-lead', 'true', wait)
    report.roles = { appearanceSaved: true, scopedArmband: true }
  }
  await writeFile(join(output, 'controls.json'), JSON.stringify(report, null, 2) + '\n')
} catch (error) {
  await page?.screenshot({ path: join(output, 'failure.png'), timeout: 2500 }).catch(() => {})
  throw error
} finally {
  if (peerPolicyAgent) await changePeerPolicy(peerPolicyAgent, 'remove')
  if (siblingPath) await context.request.delete(siblingPath, { headers }).catch(() => {})
  if (roomPath) await context.request.delete(roomPath, { headers }).catch(() => {})
  for (const id of agents) await context.request.delete('/api/agents/' + id, { headers }).catch(() => {})
  await context.close()
  await browser.close()
}
