import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'

const key = 'projects.rooms'
const timing = { timeout: 60_000 }
const createButton = (page) => page.getByRole('button', { name: '룸 만들기', exact: true })
const sidebar = (page) => page.getByRole('navigation', { name: '최근 룸', exact: true })

async function readFeature(api, path) {
  const response = await api('GET', path)
  assert.equal(response.status(), 200)
  const etag = response.headers().etag
  assert.ok(etag, 'organization feature settings returned their write version')
  const row = (await response.json()).features.find((feature) => feature.key === key)
  assert.ok(row, 'organization supplies a Rooms feature setting')
  return { row, etag }
}

async function setFeature(api, path, value, etag) {
  const response = await api('PUT', path + '/' + key, { value }, { 'If-Match': etag })
  assert.equal(response.status(), 200)
  const row = (await response.json()).features.find((feature) => feature.key === key)
  assert.equal(row.stored, value)
  return row
}

async function effectiveFeature(api) {
  const settings = await api('GET', '/api/me/settings')
  assert.equal(settings.status(), 200)
  return (await settings.json()).settings.find((feature) => feature.key === key).value
}

async function directRoom(page, room, status, expect) {
  const path = '/api/rooms/' + room.id
  const [response] = await Promise.all([
    page.waitForResponse((candidate) =>
      candidate.request().method() === 'GET' && new URL(candidate.url()).pathname === path, timing),
    page.goto('/projects/' + room.id),
  ])
  assert.equal(response.status(), status)
  const title = status === 200 ? room.name : '룸을 열 수 없습니다'
  await expect(page.getByRole('heading', { level: 1, name: title, exact: true })).toBeVisible(timing)
  if (status === 404) {
    await expect(page.getByText(room.name, { exact: true })).toHaveCount(0, timing)
    assert.equal((await response.json()).error.code, 'ROOM_NOT_FOUND')
  }
}

async function readOnly(response) {
  assert.equal(response.status(), 403)
  assert.equal((await response.json()).error.code, 'ROOM_READ_ONLY')
}

export async function verifyRoomsDrain({ owner, member, state, expect, record }) {
  const { a, b } = state.rooms
  const bPath = '/api/rooms/' + b.id
  const detail = async () => {
    const response = await owner.api('GET', bPath)
    assert.equal(response.status(), 200)
    return response.json()
  }
  const before = await detail()
  assert.ok(before.permissions.includes('can_edit_room'))
  const featurePath = '/api/orgs/' + state.org_id + '/features'
  const { row, etag } = await readFeature(owner.api, featurePath)
  assert.equal(row.value, true)
  let accidentallyCreated
  try {
    assert.equal((await setFeature(owner.api, featurePath, false, etag)).value, false)
    for (const { api } of [owner, member]) assert.equal(await effectiveFeature(api), false)
    const { page } = member
    await page.goto('/')
    const recent = sidebar(page).locator('a[href^="/projects/"]')
    await expect(recent).toHaveCount(1, timing)
    await expect(recent).toHaveAttribute('href', '/projects/' + b.id, timing)
    await sidebar(page).getByRole('link', { name: '모든 룸 보기', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'Projects', exact: true })).toBeVisible(timing)
    const directory = page.locator('#main-content a[href^="/projects/"]')
    await expect(directory).toHaveCount(1, timing)
    await expect(directory).toHaveAccessibleName(b.name, timing)
    await expect(directory).toHaveAttribute('href', '/projects/' + b.id, timing)
    await expect(createButton(page)).toHaveCount(0, timing)
    await directory.click()
    await expect(page.getByRole('heading', { name: b.name, exact: true })).toBeVisible(timing)
    await directRoom(page, a, 404, expect)
    await directRoom(page, b, 200, expect)
    assert.equal((await member.api('GET', bPath + '/participants')).status(), 200)

    await owner.page.goto('/projects')
    await expect(owner.page.locator('#main-content a[href^="/projects/"]')).toHaveCount(state.list_count, timing)
    await expect(createButton(owner.page)).toHaveCount(0, timing)
    const create = await owner.api('POST', '/api/rooms', { request_id: randomUUID() })
    if (create.status() === 201) accidentallyCreated = (await create.json()).id
    await readOnly(create)
    await readOnly(await owner.api('PATCH', bPath, {
      response_mode: before.response_mode === 'suggest' ? 'mention_only' : 'suggest',
    }))
    const after = await detail()
    assert.equal(after.response_mode, before.response_mode)
    assert.ok(!after.permissions.includes('can_edit_room'))
  } finally {
    const current = await readFeature(owner.api, featurePath)
    if (current.row.stored !== row.stored) {
      assert.equal((await setFeature(owner.api, featurePath, row.stored, current.etag)).value, true)
    }
    if (accidentallyCreated) {
      assert.equal((await owner.api('DELETE', '/api/rooms/' + accidentallyCreated)).status(), 204)
    }
    if ((await detail()).response_mode !== before.response_mode) {
      assert.equal((await owner.api('PATCH', bPath, { response_mode: before.response_mode })).status(), 200)
    }
  }
  for (const { api } of [owner, member]) assert.equal(await effectiveFeature(api), true)
  assert.ok((await detail()).permissions.includes('can_edit_room'))
  await owner.page.goto('/projects')
  await expect(createButton(owner.page)).toBeEnabled(timing)
  record('feature-off-room-drain', {
    retainedRooms: 1, revokedRoom: 404, survivingDetail: 200, participants: 200,
    ownerCreate: 403, ownerUpdate: 403, modePreserved: true, capabilityRestored: true,
  })
}
