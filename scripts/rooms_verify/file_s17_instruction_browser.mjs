import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'

export async function verifyInstructionFiles({ requester, manager, state, message, expect }) {
  const { room_id: roomId, filename, v1, v2 } = message
  assert.notEqual(v1, v2)
  assert.notEqual(roomId, state.room_id)
  const api = new URL('/api/rooms/' + roomId, state.api_url)
  const route = '/projects/' + roomId
  const first = filename + ' · 버전 1'
  const second = filename + ' · 버전 2'
  const timeout = { timeout: 30_000 }
  const edit = manager.page.getByRole('button', {
    name: '룸 지침 수정',
    exact: true,
  })
  const save = manager.page.getByRole('button', { name: '저장', exact: true })
  const field = manager.page.getByRole('textbox', {
    name: '룸 지침',
    exact: true,
  })
  const picker = manager.page.getByRole('group', {
    name: '지침에 고정할 파일 버전',
    exact: true,
  })
  const member = requester.page

  async function overview(page) {
    await page.goto(route)
    await page.getByRole('tab', { name: '개요', exact: true }).click()
  }

  async function store(expectedVersion, pins) {
    const [response] = await Promise.all([
      manager.page.waitForResponse(
        (reply) => reply.url() === api.href + '/commands' && reply.request().method() === 'POST',
        timeout,
      ),
      save.click(),
    ])
    assert.equal(response.status(), 200)
    assert.match(response.headers()['content-type'], /^text\/event-stream/i)
    const command = response.request().postDataJSON().forwardedProps.moldy
    assert.equal(command.operation, 'room_instructions')
    assert.equal(command.expectedVersion, expectedVersion)
    assert.deepEqual(command.fileVersionIds, pins)
    assert.equal(Object.hasOwn(command, 'fileVersionIds'), pins !== undefined)
    const body = await manager.page.evaluate(
      (id) => window.roomInstructionReceipts.get(id),
      command.clientRequestId,
    )
    assert.equal(typeof body, 'string', 'Missing the instruction response consumed by the page')
    const events = body
      .split(/\r?\n/)
      .filter((line) => line.startsWith('data:'))
      .map((line) => JSON.parse(line.slice(5)))
    assert.deepEqual(
      events.map((event) => event.type),
      ['RUN_STARTED', 'CUSTOM', 'RUN_FINISHED'],
    )
    assert.equal(events[1].name, 'moldy.command_receipt')
    assert.equal(events[1].value.clientRequestId, command.clientRequestId)
    assert.equal(events[1].value.version, expectedVersion + 1)
    await expect(edit).toBeVisible(timeout)
    const detail = await requester.context.request.get(api.href)
    assert.equal(detail.status(), 200)
    const readback = await detail.json()
    assert.equal(readback.instruction_version, expectedVersion + 1)
    assert.deepEqual(readback.instruction_file_version_ids, pins ?? [v1])
  }

  await Promise.all([overview(manager.page), overview(member)])
  // Chromium can discard an SSE response from its debugging buffer after the client reads it.
  // Observe the same finite command response in the page without submitting another command.
  await manager.page.evaluate((url) => {
    const fetch = window.fetch.bind(window)
    window.roomInstructionReceipts = new Map()
    window.fetch = async (...args) => {
      const response = await fetch(...args)
      if (response.url === url && response.ok && typeof args[1]?.body === 'string') {
        const command = JSON.parse(args[1].body).forwardedProps?.moldy
        if (command?.operation === 'room_instructions') {
          window.roomInstructionReceipts.set(command.clientRequestId, response.clone().text())
        }
      }
      return response
    }
  }, api.href + '/commands')
  await expect(edit).toBeVisible(timeout)
  await expect(member.getByRole('button', { name: '룸 지침 수정', exact: true })).toHaveCount(0)
  await edit.click()
  await field.fill('확인된 지침 문서 버전을 사용합니다.')
  await picker.getByRole('checkbox', { name: first, exact: true }).check()
  await expect(picker.getByRole('checkbox', { name: second, exact: true })).not.toBeChecked()
  await store(0, [v1])
  await expect(member.getByText(first, { exact: true })).toBeVisible(timeout)
  await expect(member.getByText(second, { exact: true })).toHaveCount(0)

  await edit.click()
  await expect(picker.getByRole('checkbox', { name: first, exact: true })).toBeChecked()
  await field.fill('현재 고정 버전을 유지합니다.')
  await store(1, undefined)

  await edit.click()
  await expect(picker.getByRole('checkbox', { name: first, exact: true })).toBeChecked()
  const csrf = (await manager.context.cookies(api.href)).find(
    (cookie) => cookie.name === 'moldy_csrf',
  )
  assert.ok(csrf, 'Missing editor session CSRF cookie')
  const withdrawn = await manager.context.request.delete(api.href + '/files/' + v1, {
    headers: {
      'X-CSRF-Token': csrf.value,
      'X-Client-Request-Id': randomUUID(),
    },
  })
  assert.equal(withdrawn.status(), 204)
  await expect(picker.getByRole('checkbox', { name: first, exact: true })).toHaveCount(0, timeout)
  await expect(save).toBeDisabled(timeout)
  await expect(member.getByText(first, { exact: true })).toHaveCount(0, timeout)
  assert.equal(
    (await requester.context.request.get(api.href + '/files/' + v1 + '/download')).status(),
    404,
  )
  const rendered = await manager.page.locator('body').innerHTML()
  assert.ok(!rendered.includes(v1), 'Withdrawn file ID remains in the editor DOM')
  await picker.getByRole('checkbox', { name: second, exact: true }).check()
  await store(2, [v2])
  await expect(member.getByText(second, { exact: true })).toBeVisible(timeout)
  await edit.click()
  await picker.getByRole('button', { name: '파일 고정 모두 해제', exact: true }).click()
  await store(3, [])
  await expect(member.getByText(second, { exact: true })).toHaveCount(0, timeout)
  return {
    independentlyAuthenticatedReaders: 2,
    admittedInstructionVersions: 4,
    preservedByOmission: true,
    replacedByExactVersion: true,
    revokedSelectionRemoved: true,
    blockedStaleSave: true,
    readerDownloadAfterWithdrawal: 404,
    explicitEmptyPins: true,
    readerEditButtons: 0,
  }
}
