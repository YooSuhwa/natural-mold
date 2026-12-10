import assert from 'node:assert/strict'

const timing = { timeout: 60_000 }
const roomPath = (room) => '/projects/' + room.id

async function switchOrganization({ page, api }, previousId, targetId, expect) {
  const response = await api('GET', '/api/me/organizations')
  assert.equal(response.status(), 200)
  const organizations = await response.json()
  assert.deepEqual(organizations.filter((org) => org.is_active).map((org) => org.id), [previousId])
  const target = organizations.find((org) => org.id === targetId)
  assert.ok(target, 'target organization available to the signed-in user')
  const trigger = page.getByTestId('organization-switcher-trigger')
  await trigger.click()
  const option = page.getByRole('menuitem').filter({ has: page.getByText(target.name, { exact: true }) })
  const [switched] = await Promise.all([
    page.waitForResponse((candidate) => {
      const req = candidate.request()
      return req.method() === 'POST' && new URL(req.url()).pathname === '/api/me/active-org'
        && req.postDataJSON()?.org_id === targetId
    }, timing),
    page.waitForURL((url) => url.pathname === '/', timing),
    option.click(),
  ])
  assert.equal(switched.status(), 200)
  assert.equal((await switched.json()).org_id, target.id)
  await expect(trigger.getByText(target.name, { exact: true })).toBeVisible(timing)
  await page.getByRole('link', { name: '모든 룸 보기', exact: true }).click()
  await page.waitForURL((url) => url.pathname === '/projects', timing)
  await expect(page.getByRole('heading', { level: 1, name: 'Projects', exact: true })).toBeVisible(timing)
}

async function checkDirectory({ page, api }, count, expect) {
  const response = await api('GET', '/api/rooms?limit=50')
  assert.equal(response.status(), 200)
  const { items, has_more } = await response.json()
  assert.equal(has_more, false)
  assert.equal(items.length, count)
  assert.equal(new Set(items.map((room) => room.id)).size, count)
  const main = page.locator('#main-content')
  if (!count) await expect(main.getByText('진행 중인 룸이 없습니다.', { exact: true })).toBeVisible(timing)
  const paths = (links) => links.evaluateAll((rows) => rows.map((a) => a.getAttribute('href')))
  const cards = main.locator('a[href^="/projects/"]')
  await expect.poll(() => paths(cards), timing).toEqual(items.map(roomPath))
  const sidebar = page.getByRole('navigation', { name: '최근 룸', exact: true })
  await expect.poll(() => paths(sidebar.locator('a[href^="/projects/"]')), timing)
    .toEqual(items.slice(0, 8).map(roomPath))
  return items
}

async function deniedDirectUrl({ page }, room, expect) {
  const apiPath = '/api/rooms/' + room.id
  const [read] = await Promise.all([
    page.waitForResponse((response) =>
      response.request().method() === 'GET' && new URL(response.url()).pathname === apiPath, timing),
    page.goto(roomPath(room)),
  ])
  assert.equal(read.status(), 404)
  assert.ok(!JSON.stringify(await read.json()).includes(room.name), 'denial response omits the room name')
  const main = page.locator('#main-content')
  await expect(main.getByRole('heading', { name: '룸을 열 수 없습니다', exact: true })).toBeVisible(timing)
  await expect(page.getByText(room.name, { exact: true })).toHaveCount(0, timing)
}

export async function verifyOrganizationScope({ owner, member, state, expect, record }) {
  const sessions = [owner, member]
  const primaryRooms = [state.rooms.a, state.rooms.b]
  await Promise.all(sessions.map(({ page }) => page.goto('/projects')))
  await Promise.all(sessions.map((session) =>
    switchOrganization(session, state.org_id, state.other_org_id, expect)))
  const [secondary] = await Promise.all([
    checkDirectory(owner, 2, expect),
    checkDirectory(member, 0, expect),
  ])
  assert.ok(primaryRooms.every((room) => !secondary.some((item) => item.id === room.id)))
  await Promise.all(sessions.map((session) => deniedDirectUrl(session, state.rooms.a, expect)))
  await deniedDirectUrl(member, secondary[0], expect)

  await Promise.all(sessions.map((session) =>
    switchOrganization(session, state.other_org_id, state.org_id, expect)))
  const [ownerRooms, memberRooms] = await Promise.all([
    checkDirectory(owner, state.list_count, expect),
    checkDirectory(member, 2, expect),
  ])
  for (const listed of [ownerRooms, memberRooms]) {
    assert.ok(primaryRooms.every((room) => listed.some((item) => item.id === room.id && item.name === room.name)))
    assert.ok(secondary.every((room) => !listed.some((item) => item.id === room.id)))
  }
  await Promise.all(sessions.map((session) => deniedDirectUrl(session, secondary[0], expect)))
  record('browser-organization-scope', {
    users: sessions.length, switches: 4, primaryOwnerRooms: ownerRooms.length,
    primaryMemberRooms: memberRooms.length, secondaryOwnerRooms: secondary.length,
    secondaryMemberRooms: 0, directUrlDenials: 5,
  })
}
