import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, enterOffice, expect, loginOfficeContext, openOfficeDrawer } from './office_live_session.mjs'

const [origin, fixtureFile, output] = process.argv.slice(2)
assert.equal(new URL(origin).hostname, '127.0.0.1')
const fixture = JSON.parse(await readFile(fixtureFile, 'utf8'))
fixture.app_url = origin
await mkdir(output, { recursive: true })
const browser = await chromium.launch({
  channel: 'chromium',
  args: process.platform === 'darwin' ? ['--use-gl=angle', '--use-angle=metal'] : [],
})

try {
  const context = await loginOfficeContext(browser, fixture, 'manager')
  const prefix = '/api/rooms/' + fixture.room_id
  async function runPlan(employee, marker, statuses) {
    const key = randomUUID()
    const csrf = (await context.cookies()).find((cookie) => cookie.name === 'moldy_csrf')
    const response = await context.request.post(prefix + '/commands', {
      headers: { 'X-CSRF-Token': csrf.value, Accept: 'text/event-stream' },
      data: {
        threadId: fixture.room_id, runId: 'mctl1:room_post:' + key, protocolVersion: '1.0',
        messages: [], tools: [], context: [], state: {},
        forwardedProps: { moldy: {
          operation: 'room_post', clientRequestId: key,
          text: `오피스 개인 계획 실행 검수 ${Date.now()} ${marker}`,
          recipientIds: [{ kind: 'agent', id: employee }],
        } },
      },
    })
    assert.equal(response.status(), 200)
    const receipt = (await response.text()).split('\n').filter((row) => row.startsWith('data:'))
      .map((row) => JSON.parse(row.slice(5))).find((event) => event.name === 'moldy.command_receipt').value
    const [assignment] = receipt.assignmentIds
    assert.equal(receipt.assignmentIds.length, 1)
    const path = `${prefix}/assignments/${assignment}/office-record?attempt_no=1`
    let record
    await expect.poll(async () => {
      const read = await context.request.get(path)
      if (!read.ok()) return [read.status()]
      record = await read.json()
      return record.runs.flatMap((run) => run.plan.map(({ status }) => status))
    }, { timeout: 90_000, intervals: [1_000, 2_500] }).toEqual(statuses)
    assert.equal(record.runs.length, 1)
    assert.equal(record.runs[0].tools.filter(({ name, status }) => name === 'write_todos' && status === 'completed').length, 1)
    return { employee, assignment, path, itemCount: record.runs[0].plan.length, runId: record.runs[0].id }
  }
  const employee = fixture.free_recipient_agent_id
  const first = await runPlan(employee, 'E2E_RUNTIME_TODO_POLICY', ['completed', 'pending'])
  const separate = await runPlan(employee, 'E2E_LANGGRAPH_V3', ['completed', 'in_progress', 'pending'])
  const teammate = await runPlan(fixture.agent_with_appearance, 'E2E_RUNTIME_TODO_POLICY', ['completed', 'pending'])
  assert.equal(new Set([first.runId, separate.runId, teammate.runId]).size, 3)
  const observer = await loginOfficeContext(browser, fixture, 'observer')
  const projection = await observer.request.get(first.path)
  assert.ok(projection.status() === 404 || (projection.ok() && !(await projection.json()).runs.length))

  const page = await context.newPage()
  const timeout = { timeout: 15_000 }
  await enterOffice(page, fixture.room_id, origin)
  await openOfficeDrawer(page, 'roster')
  await page.locator(`[data-office-roster-id="${employee}"]`).click(timeout)
  await page.getByRole('tab', { name: '일지', exact: true }).click(timeout)
  const panel = page.locator('[data-office-panel="person"]')
  await panel.getByLabel('업무 고르기').selectOption(first.assignment, timeout)
  await panel.getByText('트레이스', { exact: true }).click(timeout)
  await expect(panel.getByText('개인 계획 기록', { exact: true })).toBeVisible(timeout)
  await page.screenshot({ path: join(output, 'desktop-record.png') })
  await panel.getByLabel('업무 고르기').selectOption(separate.assignment, timeout)
  await expect(panel.getByText('트레이스', { exact: true })).toBeVisible(timeout)
  await writeFile(join(output, 'record.json'), JSON.stringify({
    planItemsByAssignment: [first.itemCount, separate.itemCount, teammate.itemCount],
    showedCompletedTrace: true,
    observerReceivedRunDetails: false,
  }, null, 2))
} finally {
  await browser.close()
}
