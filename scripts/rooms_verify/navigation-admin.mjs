import assert from 'node:assert/strict'

import { verifyArchivedRoomControls, verifyRoomAgentSettings } from './navigation-agent-settings.mjs'

const timeout = 30_000

async function mutation(page, method, path, control, status) {
  const [response] = await Promise.all([
    page.waitForResponse(
      (candidate) =>
        candidate.request().method() === method && new URL(candidate.url()).pathname === path,
      { timeout },
    ),
    control.click(),
  ])
  assert.equal(response.status(), status, method + ' ' + path)
  return response
}

async function listed(api, roomId, archived) {
  let offset = 0
  for (;;) {
    const query = new URLSearchParams({ archived: String(archived), limit: '50', offset: String(offset) })
    const response = await api('GET', '/api/rooms?' + query)
    assert.equal(response.status(), 200)
    const { items, has_more } = await response.json()
    if (items.some((item) => item.id === roomId)) return true
    if (!has_more) return false
    assert.ok(items.length > 0, 'room list advances when another page is available')
    offset += items.length
  }
}

export async function verifyRoomManagement({ page, expect, appUrl, api, record }) {
  const allRooms = new URL('/projects', appUrl).href
  await page.goto(allRooms)
  const create = page.getByRole('button', { name: '룸 만들기', exact: true })
  const created = await mutation(page, 'POST', '/api/rooms', create, 201)
  const { id } = await created.json()
  assert.match(id, /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i)
  const createBody = created.request().postDataJSON()
  assert.deepEqual(Object.keys(createBody), ['request_id'])
  assert.match(createBody.request_id, /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i)
  const link = '/projects/' + id
  const path = '/api/rooms/' + id
  const detailUrl = new URL(link, appUrl).href
  await expect(page).toHaveURL(detailUrl, { timeout })
  await expect(page.getByRole('heading', { level: 1, name: '새 룸', exact: true })).toBeVisible({ timeout })
  const detail = await api('GET', path)
  assert.equal(detail.status(), 200)
  const room = await detail.json()
  assert.equal(room.id, id)
  assert.equal(room.name, null)
  assert.equal(room.archived_at, null)
  assert.equal(await listed(api, id, false), true)
  await verifyRoomAgentSettings({ page, path, expect, mutation, record })

  await page.getByRole('button', { name: '룸 보관', exact: true }).click()
  const archive = page.getByRole('alertdialog', { name: '룸을 보관할까요?' })
  await mutation(
    page, 'POST', path + '/archive', archive.getByRole('button', { name: '보관', exact: true }), 200,
  )
  assert.equal(await listed(api, id, false), false)
  assert.equal(await listed(api, id, true), true)
  const readOnly = await api('GET', path)
  assert.equal(readOnly.status(), 200)
  assert.ok((await readOnly.json()).archived_at)

  await page.goto(allRooms)
  const archived = page.getByRole('button', { name: '보관됨', exact: true })
  await archived.click()
  await expect(archived).toHaveAttribute('aria-pressed', 'true', { timeout })
  const archivedRoom = page.getByRole('main').locator('a[href="' + link + '"]')
  await expect(archivedRoom).toHaveAccessibleName('새 룸', { timeout })
  await archivedRoom.click()
  await expect(page).toHaveURL(detailUrl, { timeout })
  await verifyArchivedRoomControls(page, expect)

  const restore = page.getByRole('button', { name: '룸 복원', exact: true })
  await mutation(page, 'POST', path + '/restore', restore, 200)
  await expect(page.getByRole('button', { name: '룸 보관', exact: true })).toBeVisible({ timeout })
  const mode = page.getByRole('combobox', { name: '에이전트 응답 방식', exact: true })
  await expect(mode).toContainText('담당 에이전트 추천', { timeout })
  assert.equal(await listed(api, id, true), false)
  assert.equal(await listed(api, id, false), true)

  await page.getByRole('button', { name: '룸 삭제', exact: true }).click()
  const remove = page.getByRole('alertdialog', { name: '룸을 삭제할까요?' })
  await mutation(page, 'DELETE', path, remove.getByRole('button', { name: '삭제', exact: true }), 204)
  assert.equal((await api('GET', path)).status(), 404)
  assert.equal(await listed(api, id, false), false)
  assert.equal(await listed(api, id, true), false)
  await page.goto(detailUrl)
  await expect(page.getByRole('heading', { name: '룸을 열 수 없습니다', exact: true })).toBeVisible({ timeout })
  await record('room-management', {
    created: 201, archived: 200, restored: 200, deleted: 204, deletedDetail: 404,
    archivedModeReadOnly: true, archivedInviteHidden: true, restoredModePreserved: true,
  })
}
