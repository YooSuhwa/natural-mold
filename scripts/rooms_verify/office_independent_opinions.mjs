// Local live fixture. Use a Room with manual routing and two available agents.
// The test leaves one real request and its two results in that isolated Room.
import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { setTimeout as pause } from 'node:timers/promises'
import { chromium, enterOffice, expect, loginOfficeContext, openOfficeDrawer } from './office_live_session.mjs'

const [origin, fixturePath, output] = process.argv.slice(2)
assert.equal(new URL(origin).hostname, '127.0.0.1')
const fixture = { ...JSON.parse(await readFile(fixturePath, 'utf8')), app_url: origin }
const room = fixture.room_id
assert.ok(room)
await mkdir(output, { recursive: true })
const browser = await chromium.launch({
  channel: 'chromium',
  args: process.platform === 'darwin' ? ['--use-gl=angle', '--use-angle=metal'] : ['--use-angle=swiftshader'],
})

try {
  const context = await loginOfficeContext(browser, fixture, 'manager', {
    viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true,
  })
  const history = async () => {
    const read = () => context.request.get('/api/rooms/' + room + '/history')
    let response = await read()
    for (let retry = 0; response.status() === 429 && retry < 3; retry++) {
      const body = await response.json()
      assert.equal(body.detail?.code ?? body.error?.code, 'ROOM_READ_BUSY')
      assert.equal(response.headers()['retry-after'], '1')
      await pause(1000)
      response = await read()
    }
    assert.equal(response.status(), 200, 'Room history')
    return response.json()
  }
  const people = (await history()).participants.filter(p => p.kind === 'agent' && p.canRequest)
  assert.ok(people.length >= 2)
  const page = await context.newPage()
  const button = (root, name) => root.getByRole('button', { name, exact: true })
  const shot = name => page.screenshot({ path: join(output, name + '.png') })
  await enterOffice(page, room, origin)
  await openOfficeDrawer(page, 'menu')
  await button(page.locator('#office-room-menu'), '할로윈').tap()
  await page.locator('[data-office-menu-toggle]').tap()
  const chat = page.getByRole('region', { name: '룸 대화' })
  await button(chat, '업무 맡기기').tap()
  const askFirst = process.argv.includes('--ask-first')
  const question = '소풍 ' + randomUUID().slice(0, 6) +
    ' 준비 중입니다. 8명이 화분을 하나씩 가져갈 때, 여분을 몇 개 더 준비할까요? 각자 의견과 이유를 한 문장으로 알려주세요.' +
    (askFirst ? ' 두 분 모두 추천 전에 여분의 용도를 저에게 먼저 물어봐 주세요.' : '')
  await chat.getByRole('textbox', { name: '룸 메시지' }).fill(question)
  await button(chat, '보내기').tap()
  await button(chat, '배정 확인하기').tap({ timeout: 35_000 })
  const detail = page.getByRole('article', { name: '업무 상세' })
  await expect(detail).toContainText(question)
  const panel = detail.locator('.work-opinions')
  await panel.locator('summary').tap()
  const choose = panel.getByRole('checkbox')
  const submit = panel.locator('.work-primary')
  await choose.first().tap()
  await expect(submit).toBeDisabled()
  await choose.nth(1).tap()
  await expect(submit).toBeEnabled()
  await button(panel, '선택 초기화').tap()
  await expect(submit).toBeDisabled()
  await choose.first().tap()
  await choose.nth(1).tap()
  await submit.scrollIntoViewIfNeeded()
  const selected = await panel.locator('label:has(input:checked) strong').allTextContents()
  assert.equal(selected.length, 2)
  assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth + 1))
  await shot('choose')
  await submit.tap()
  await expect(panel).toHaveCount(0)
  // An opinion may require a clarification. Keep the completed opinion and
  // answer the other assignee through its own dialogue, without a new post.
  const pending = detail.locator('.work-card').filter({ has: button(page, '응답하기') }).first()
  let clarifications = 0
  while (clarifications < selected.length) {
    let finished = false
    await expect.poll(async () => {
      finished = await detail.locator('.work-result').count() === 2
      return finished || await pending.isVisible()
    }, { timeout: 100_000 }).toBe(true)
    if (finished) break
    await expect(detail.locator('.work-request')).toContainText(question)
    const respondent = await pending.locator('h3').innerText()
    assert.ok(selected.includes(respondent))
    const answered = detail.locator('.work-card').filter({ has: page.getByRole('heading', { name: respondent, exact: true }) })
    await button(answered, '응답하기').tap()
    const prompt = page.getByRole('dialog', { name: '질문' })
    await expect(prompt).toContainText(/여분|예비|화분|파손/)
    const explanation = '운반하다 깨질 경우를 대비하려고 해요. 추가 참가자는 없고 여분은 아직 없어요.'
    await prompt.locator('textarea').fill(explanation)
    await shot('clarify-' + ++clarifications)
    await button(prompt, '보내기').tap()
    await expect(prompt).toBeHidden({ timeout: 30_000 })
    await page.locator('.office-inbox-toggle').tap()
    const desk = page.getByRole('dialog', { name: '업무함' })
    await desk.getByRole('searchbox').fill(question.slice(0, 9))
    await desk.locator('.work-list button').filter({ hasText: question }).tap()
    await expect(answered).toBeVisible()
    assert.equal(await button(answered, '응답하기').count(), 0, 'Answered question remained available after reopening')
  }
  await expect(detail.locator('.work-result')).toHaveCount(2, { timeout: 100_000 })
  await expect(detail.locator('.work-request')).toHaveAttribute('data-stage', 'ready', { timeout: 40_000 })
  await shot('answers')
  const cards = detail.locator('.work-card')
  await expect(cards).toHaveCount(2)
  assert.deepEqual((await cards.locator(':scope > header > h3').allTextContents()).sort(), selected.sort())
  for (const card of await cards.all()) {
    await expect(card).toHaveAttribute('data-state', 'completed')
    await expect(card.locator('.work-result')).toHaveCount(1)
    await card.locator('.work-result').scrollIntoViewIfNeeded()
    assert.ok(await card.evaluate(node => node.scrollWidth <= node.clientWidth + 1))
  }
  await shot('both-results')
  await page.close()
  const record = await history()
  const messages = record.messages.filter(m => m.body === question)
  assert.equal(messages.length, 1)
  assert.equal(messages[0].mentions.length, 0)
  const assigned = record.assignments.filter(a => a.messageId === messages[0].id)
  assert.equal(assigned.length, 2)
  assert.equal(new Set(assigned.map(a => a.assignee.id)).size, 2)
  assert.deepEqual(assigned.map(a => a.assignee.displayName).sort(), selected)
  const waits = record.items.filter(i => i.kind === 'wait' && assigned.some(a => a.id === i.assignmentId))
  assert.ok(waits.every(w => w.status === 'resumed'))
  assert.equal(waits.length, clarifications)
  if (askFirst) assert.ok(clarifications > 0)
  const results = []
  for (const agent of assigned) {
    assert.equal(agent.status, 'completed')
    assert.equal(agent.planStep?.output, 'opinion')
    assert.equal(agent.planStep?.state, 'completed')
    const items = record.items.filter(x => x.assignmentId === agent.id && x.kind === 'result')
    assert.equal(items.length, 1)
    assert.ok(items[0].body.trim())
    results.push({ status: agent.status, output: agent.planStep.output, length: items[0].body.length })
  }
  await writeFile(join(output, 'result.json'), JSON.stringify({ posts: messages.length, clarifications, results }, null, 2))
} finally {
  await browser.close()
}
