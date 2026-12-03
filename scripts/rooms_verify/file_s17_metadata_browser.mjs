import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'

const timing = { timeout: 45_000 }
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i

function row(page, id) {
  assert.match(id, uuid)
  return page.locator(`[data-moldy-file-version-id="${id}"]`)
}

const button = (root, name) => root.getByRole('button', { name, exact: true })

async function openShelf(page, roomId) {
  await page.goto('/projects/' + roomId)
  await page.getByRole('tab', { name: '파일', exact: true }).click(timing)
}

async function list(context, base) {
  const response = await context.request.get(base)
  assert.equal(response.status(), 200)
  assert.match(response.headers()['cache-control'] ?? '', /\bno-store\b/)
  return (await response.json()).items
}

async function digest(context, base, id) {
  const response = await context.request.get(base + '/' + id + '/preview')
  assert.equal(response.status(), 200)
  assert.match(response.headers()['cache-control'] ?? '', /\bno-store\b/)
  return createHash('sha256')
    .update(await response.body())
    .digest('hex')
}

async function rename({ page }, base, reviewed, name) {
  const path = base + '/' + reviewed.id + '/rename'
  await button(row(page, reviewed.id), '이름 변경').click(timing)
  const dialog = page.getByRole('dialog', { name: '이름 변경', exact: true })
  await dialog.getByRole('textbox', { name: '새 파일 이름', exact: true }).fill(name)
  const [response] = await Promise.all([
    page.waitForResponse(
      (reply) => reply.request().method() === 'POST' && reply.url() === path,
      timing,
    ),
    button(dialog, '저장').click(),
  ])
  assert.equal(response.status(), 201)
  assert.match(response.headers()['cache-control'] ?? '', /\bno-store\b/)
  const input = response.request().postDataJSON()
  assert.match(input.client_request_id, uuid)
  assert.equal(input.expected_version, reviewed.version)
  assert.equal(input.name, name)
  const next = await response.json()
  assert.notEqual(next.id, reviewed.id)
  assert.equal(next.file_id, reviewed.file_id)
  assert.equal(next.sha256, reviewed.sha256)
  assert.equal(next.byte_size, reviewed.byte_size)
  assert.equal(next.name, name)
  return next
}

export async function verifyFileMetadata({ requester, manager, reader, state, message, expect }) {
  const { room_id: roomId, filename, v1, digest: expectedDigest } = message
  assert.notEqual(roomId, state.room_id)
  const base = new URL(`/api/rooms/${roomId}/files`, state.api_url).href
  await Promise.all([requester, manager, reader].map(({ page }) => openShelf(page, roomId)))
  const roles = [
    [requester, true, false],
    [manager, true, true],
    [reader, false, false],
  ]
  let reviewed
  for (const [session, canEdit, canRevoke] of roles) {
    const file = (await list(session.context, base)).find((item) => item.id === v1)
    assert.ok(file)
    assert.equal(file.version, 1)
    assert.equal(file.source_kind, 'reference')
    assert.equal(file.author.kind, 'user')
    assert.equal(file.author.id, message.manager_id)
    assert.equal(file.author.displayName, message.author_name)
    assert.equal(file.related_assignment_id, null)
    assert.equal(file.can_revoke, canRevoke)
    const entry = row(session.page, v1)
    await expect(entry.getByText(filename, { exact: true })).toBeVisible(timing)
    await expect(entry.getByText('참고 파일', { exact: true })).toBeVisible(timing)
    await expect(entry).toContainText(message.author_name)
    await expect(entry.locator('time')).toHaveAttribute('datetime', message.created_at)
    await expect(button(entry, '이름 변경')).toHaveCount(Number(canEdit), timing)
    await expect(button(entry, '공개 철회')).toHaveCount(Number(canRevoke), timing)
    await expect(button(entry, '관련 작업')).toHaveCount(0)
    if (session === requester) reviewed = file
  }
  assert.ok(reviewed)
  const ext = filename.slice(filename.lastIndexOf('.'))
  const secondName = 'sibling-renamed-two' + ext
  const thirdName = 'sibling-renamed-three' + ext
  const second = await rename(requester, base, reviewed, secondName)
  assert.equal(second.version, 2)
  assert.equal(second.author.id, message.manager_id)
  assert.equal(await digest(reader.context, base, v1), expectedDigest)
  assert.equal(await digest(reader.context, base, second.id), expectedDigest)
  const former = row(manager.page, second.id)
  await expect(former).toContainText(secondName, timing)
  await button(former, '공개 철회').click(timing)
  const [withdrawn] = await Promise.all([
    manager.page.waitForResponse(
      (reply) => reply.request().method() === 'DELETE' && reply.url() === `${base}/${second.id}`,
      timing,
    ),
    button(manager.page.getByRole('alertdialog'), '공개 철회').click(),
  ])
  assert.equal(withdrawn.status(), 204)
  const restoreHead = row(requester.page, v1)
  await expect(button(restoreHead, '이름 변경')).toBeVisible(timing)
  await expect(row(requester.page, second.id)).toHaveCount(0, timing)
  assert.equal(
    (await reader.context.request.get(base + '/' + second.id + '/download')).status(),
    404,
  )
  const third = await rename(requester, base, reviewed, thirdName)
  assert.equal(third.version, 3)
  const visible = (await list(reader.context, base)).filter(
    (item) => item.file_id === reviewed.file_id,
  )
  assert.deepEqual(visible.map((item) => item.version).sort(), [1, 3])
  assert.ok(
    visible.every(
      (item) => item.sha256 === expectedDigest && item.author.id === message.manager_id,
    ),
  )
  await expect(row(reader.page, third.id)).toContainText(thirdName, timing)
  return {
    status: 'passed',
    revisions: [1, 2, 3],
    readableAfterWithdrawal: [1, 3],
    sameBytes: true,
    originalUploader: true,
    explicitVersionRevoke: true,
    editorRenamed: true,
    viewerReadOnly: true,
  }
}

export async function verifyResultAttribution({
  requester,
  reader,
  state,
  versionId,
  assignmentId,
  expectedAgentId,
  expect,
}) {
  const base = new URL(`/api/rooms/${state.room_id}/files`, state.api_url).href
  const [requesterList, readerList] = await Promise.all(
    [requester, reader].map(({ context }) => list(context, base)),
  )
  const owner = requesterList.find((file) => file.id === versionId)
  const member = readerList.find((file) => file.id === versionId)
  assert.ok(owner && member)
  assert.equal(owner.source_kind, 'shared_result')
  assert.equal(owner.author.kind, 'agent')
  assert.equal(owner.author.id, expectedAgentId)
  assert.equal(owner.related_assignment_id, assignmentId)
  assert.equal(member.source_kind, 'shared_result')
  assert.equal(member.related_assignment_id, null)
  const page = await requester.context.newPage()
  try {
    await openShelf(page, state.room_id)
    const preview = row(page, versionId)
    await expect(preview.getByText('공유 결과', { exact: true })).toBeVisible(timing)
    await expect(preview).toContainText(owner.author.displayName)
    await expect(preview.locator('time')).toHaveAttribute('datetime', owner.created_at)
    const [detail] = await Promise.all([
      page.waitForResponse(
        (reply) =>
          reply.url() ===
            new URL(
              `/api/rooms/${state.room_id}/assignments/${assignmentId}/snapshot`,
              state.api_url,
            ).href && reply.request().method() === 'GET',
        timing,
      ),
      button(preview, '관련 작업').click(timing),
    ])
    assert.equal(detail.status(), 200)
    await expect(page.getByRole('dialog', { name: '배정 상세', exact: true })).toBeVisible(timing)
    const memberRow = row(reader.page, versionId)
    await expect(memberRow).toContainText('공유 결과', timing)
    await expect(
      memberRow.getByRole('button', {
        name: '관련 작업',
        exact: true,
        includeHidden: true,
      }),
    ).toHaveCount(0)
    return {
      status: 'passed',
      agentAuthor: true,
      requesterOpenedOrigin: true,
      memberOriginAbsent: true,
    }
  } finally {
    await page.close()
    await reader.page.bringToFront()
  }
}
