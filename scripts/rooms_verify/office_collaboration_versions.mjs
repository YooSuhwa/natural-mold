// Follow one genuine handoff from the 3D envelope to the exact Rooms result as three users.
import assert from 'node:assert/strict'
import path from 'node:path'
import { writeFile } from 'node:fs/promises'
import { enterOffice, expect, loginOfficeContext } from './office_live_session.mjs'
import { observeOfficeObjects, pickOfficeObject } from './office_collaboration_pick.mjs'

const wait = { timeout: 45_000 }
const row = (page, kind, id) => page.locator(
  `[data-office-collaboration-kind="${kind}"][data-office-collaboration-id="${id}"]`,
)
const message = (page, id) => page.locator(`[data-moldy-message-id="${id}"]`)

export async function followOriginal(page, roomId, handoff, output, role) {
  const action = page.locator('[data-office-collaboration-open]')
  await expect(action).toBeEnabled(wait)
  // Document navigation can release the old renderer's response bodies. Re-read the
  // same authorized resource for the content oracle, keeping the real UI HTTP status.
  async function responseBody(response) {
    assert.equal(response.status(), 200)
    try { return await response.json() } catch {
      const fresh = await page.context().request.get(response.url())
      assert.equal(fresh.status(), 200)
      return fresh.json()
    }
  }
  const [authorized, detail] = await Promise.all([
    page.waitForResponse(response => {
      const url = new URL(response.url())
      return url.pathname === '/api/rooms/' + roomId + '/history' &&
        url.searchParams.get('around') === handoff.resultId &&
        url.searchParams.get('limit') === '1' && response.request().method() === 'GET'
    }, wait).then(responseBody),
    role === 'requester' ? page.waitForResponse(response => new URL(response.url()).pathname ===
      `/api/rooms/${roomId}/assignments/${handoff.successorAssignmentId}/snapshot`, wait).then(responseBody) : null,
    action.click(),
  ])
  if (detail) {
    const assignment = detail.assignments.find(a => a.id === handoff.successorAssignmentId)
    assert.equal(assignment.handoff.resultId, handoff.resultId)
    assert.equal(assignment.handoff.version, handoff.version)
    assert.ok(assignment.detailAllowed)
  }
  const item = authorized.items.find(item => item.id === handoff.resultId && item.kind === 'result')
  assert.ok(item, 'Authorized history omitted the selected result')
  assert.equal(item.status, 'published')
  assert.equal(item.assignmentId, handoff.expectedAssignmentId)
  assert.equal(item.resultVersion, handoff.version)
  const source = authorized.messages.find(value => value.id === handoff.resultId)
  assert.equal(source.body, 'Evidence item 3.')
  assert.equal(source.version, handoff.version)
  await page.waitForURL(url => url.pathname === '/projects/' + roomId &&
    url.searchParams.get('msg') === handoff.resultId && url.searchParams.get('thread') === source.threadId, wait)
  const thread = page.getByRole('complementary', { name: '스레드', exact: true })
  const replies = thread.getByRole('region', { name: '스레드 답글', exact: true })
  const selected = message(replies, handoff.resultId).filter({ hasText: source.body })
  await expect(selected).toBeVisible(wait)
  await expect(selected).toBeInViewport(wait)
  await expect(selected).toHaveAttribute('data-moldy-message-version', String(handoff.version), wait)
  await expect(selected).toHaveAttribute('data-room-assignment-id', handoff.expectedAssignmentId, wait)
  await expect(selected).toHaveAttribute('data-moldy-author-kind', 'agent', wait)
  // The request and the later successor have distinct IDs in the same work thread.
  assert.notEqual(source.id, handoff.successorResultId)
  const request = message(thread, handoff.messageId).filter({ hasText: 'E2E_ROOM_HANDOFF_SAMPLE 3' })
  await expect(request).toBeVisible(wait)
  await expect(selected).toHaveAttribute('aria-current', 'location', wait)
  await page.screenshot({ path: path.join(output, role + '-original.png') })
  return { resultId: item.id, version: source.version, threadId: source.threadId,
    messageId: handoff.messageId, assignmentId: item.assignmentId, body: source.body }
}

async function participant({ browser, fixture, base, output }, role) {
  const data = fixture.versions
  const { handoff, roomId } = data
  const context = await loginOfficeContext(browser, { ...fixture, app_url: base }, role)
  const page = await context.newPage()
  const errors = []
  const rejected = []
  const reads = []
  try {
    const writes = []
    const readReceipts = []
    page.on('pageerror', error => errors.push(error.message))
    page.on('request', request => {
      const url = new URL(request.url())
      if (!url.pathname.startsWith('/api/rooms/' + roomId) ||
        ['GET', 'HEAD', 'OPTIONS'].includes(request.method())) return
      if (url.pathname.endsWith('/read') && new URL(page.url()).pathname === '/projects/' + roomId) {
        readReceipts.push(request.method())
      } else writes.push([request.method(), url.pathname])
    })
    page.on('response', async reply => {
      const pathname = new URL(reply.url()).pathname
      if (pathname.startsWith('/api/rooms/')) reads.push([Date.now(), reply.status(), pathname.slice(pathname.indexOf(roomId) + roomId.length)])
      if (reply.status() >= 400) {
        const body = await reply.json().catch(() => ({}))
        rejected.push([reply.status(), pathname, body.error?.code ?? body.detail?.code])
      }
    })
    await observeOfficeObjects(page)
    await enterOffice(page, roomId, base)
    const envelope = row(page, 'handoff', handoff.successorAssignmentId)
    const publication = row(page, 'published', `result:${handoff.resultId}:${handoff.version}`)
    await expect(publication).toBeAttached(wait)
    let pointer
    if (role === 'requester') {
      await expect(envelope).toBeAttached(wait)
      await page.getByRole('button', { name: '서가 보기', exact: true }).click()
      pointer = await pickOfficeObject(page, { kind: 'handoff', id: handoff.successorAssignmentId }, () =>
        expect(envelope).toHaveAttribute('aria-expanded', 'true', { timeout: 250 }).then(() => true, () => false))
      await expect(page.locator('[data-office-collaboration-open]')).toHaveText('인계한 결과 열기', wait)
      await page.screenshot({ path: path.join(output, 'requester-envelope.png') })
    } else {
      await expect(envelope).toHaveCount(0, wait)
      await expect.poll(() => page.evaluate(id => window.officeObjectPoints({ kind: 'handoff', id }).length,
        handoff.successorAssignmentId), wait).toBe(0)
      await publication.click()
      await expect(page.locator('[data-office-collaboration-open]')).toHaveText('결과 버전 열기', wait)
      await page.screenshot({ path: path.join(output, 'manager-published-result.png') })
    }
    const source = await followOriginal(page, roomId, handoff, output, role)
    assert.deepEqual(errors, [])
    assert.deepEqual(writes, [])
    return { envelopeVisible: role === 'requester', pointer, source, roomWrites: writes, twoDimensionalReadReceipts: readReceipts.length, browserErrors: errors }
  } catch (error) {
    await writeFile(path.join(output, role + '-failure.json'), JSON.stringify({
      url: page.url(), errors, reads, rejected, body: (await page.locator('body').innerText()).slice(0, 4000),
    }, null, 2))
    throw error
  } finally {
    await context.close()
  }
}

export async function run(options) {
  const { browser, base, fixture } = options
  const { roomId, handoff } = fixture.versions
  assert.equal(fixture.rooms.version, roomId)
  assert.equal(handoff.pinnedInputFileVersionId, fixture.versions.publicFileVersions.earlierVersionId)
  const requester = await participant(options, 'requester')
  const manager = await participant(options, 'manager')
  const context = await loginOfficeContext(browser, { ...fixture, app_url: base }, 'outsider')
  try {
    const page = await context.newPage()
    const path = '/api/rooms/' + roomId
    const [denied] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === path, wait),
      page.goto(base + '/office/rooms/' + roomId),
    ])
    assert.equal(denied.status(), 404)
    await expect(page.getByText('이 룸을 열 수 없습니다.', { exact: true })).toBeVisible(wait)
    await expect(page.locator('[data-office-collaboration-kind]')).toHaveCount(0)
    const direct = await context.request.get(path + '/history', { params: { around: handoff.resultId, limit: 1 } })
    assert.equal(direct.status(), 404)
    return { roomId, requester, manager, outsider: { room: denied.status(), original: direct.status() } }
  } finally {
    await context.close()
  }
}
