import assert from 'node:assert/strict'
import {
  enterRoom, expect, expectStaffCleared, staff, waitForOffice, withUser,
} from './office_live_probe.mjs'

const timing = { timeout: 45_000 }
const rooms = 'projects.rooms'
const office = 'projects.rooms.office'
const officeLink = (page) => page.getByRole('link', { name: '3D로 보기', exact: true })
const officePath = (room) => '/office/rooms/' + room
const rosterPath = (room) => '/api/rooms/' + room + '/office-roster'

async function effective(api, key) {
  const response = await api('GET', '/api/me/settings')
  assert.equal(response.status(), 200)
  const row = (await response.json()).settings.find((feature) => feature.key === key)
  assert.ok(row, 'expected effective feature ' + key)
  return row
}

async function feature(api, path, key) {
  const response = await api('GET', path)
  assert.equal(response.status(), 200)
  const etag = response.headers().etag
  const row = (await response.json()).features.find((item) => item.key === key)
  assert.ok(row && etag, 'expected versioned feature ' + key)
  return { row, etag }
}

async function setFeature(api, path, key, value) {
  const current = await feature(api, path, key)
  if (current.row.stored === value) return
  const response = await api('PUT', path + '/' + key, { value }, { 'If-Match': current.etag })
  assert.equal(response.status(), 200)
  assert.equal((await feature(api, path, key)).row.stored, value)
}

async function whileDisabled(api, path, key, check) {
  const { row } = await feature(api, path, key)
  assert.equal(row.value, true, key + ' must start enabled')
  try {
    await setFeature(api, path, key, false)
    assert.equal((await effective(api, key)).value, false)
    await check()
  } finally {
    await expect(async () => {
      await setFeature(api, path, key, row.stored)
      assert.equal((await effective(api, key)).value, true)
    }).toPass({ timeout: 45_000, intervals: [500, 1500, 3000] })
  }
}

async function roomHeading(page, api, roomId) {
  const response = await api('GET', '/api/rooms/' + roomId)
  assert.equal(response.status(), 200)
  const { name } = await response.json()
  await page.goto('/projects/' + roomId)
  await expect(page.getByRole('heading', { name: name || '새 룸', level: 1, exact: true })).toBeVisible(timing)
}

async function selectOrganization(page, api, orgId) {
  const response = await api('GET', '/api/me/organizations')
  assert.equal(response.status(), 200)
  const target = (await response.json()).find((row) => row.id === orgId)
  assert.ok(target && !target.is_active, 'expected a different organization')
  await page.getByTestId('organization-switcher-trigger').click()
  const changed = page.waitForResponse((res) => {
    const req = res.request()
    return new URL(res.url()).pathname === '/api/me/active-org'
      && req.method() === 'POST' && req.postDataJSON()?.org_id === orgId
  }, timing)
  await page.getByRole('menuitem').filter({ has: page.getByText(target.name, { exact: true }) }).click()
  assert.equal((await changed).status(), 200)
}

async function verifyOrgChange({ context, page, api }, fixture) {
  await enterRoom(page, fixture)
  await waitForOffice(page, fixture)
  const other = await context.newPage()
  let visitedHome = false
  const observeNavigation = (request) => {
    if (request.isNavigationRequest() && new URL(request.url()).pathname === '/office/') visitedHome = true
  }
  page.on('request', observeNavigation)
  try {
    await other.goto('/projects')
    await selectOrganization(other, api, fixture.other_org_id)
    await page.bringToFront()
    await expect.poll(() => visitedHome, timing).toBe(true)
    assert.equal((await api('GET', rosterPath(fixture.room_id))).status(), 404)
    assert.equal((await api('GET', rosterPath(fixture.other_org_room_id))).status(), 200)
    const list = await api('GET', '/api/rooms?limit=2')
    assert.equal(list.status(), 200)
    const { items, has_more: hasMore } = await list.json()
    if (items.length === 1 && !hasMore) {
      assert.equal(items[0].id, fixture.other_org_room_id)
      await expect(page).toHaveURL((url) => url.pathname === officePath(items[0].id), timing)
      await expect(page.getByText('이 룸에 추가한 에이전트가 없습니다.', { exact: true })).toBeVisible(timing)
    } else {
      await expect(page).toHaveURL((url) => url.pathname === '/office/rooms', timing)
      await expect(page.locator(`a[href="${officePath(fixture.other_org_room_id)}"]`)).toBeVisible(timing)
    }
    await expectStaffCleared(page, fixture)
  } finally {
    page.off('request', observeNavigation)
    const restored = await api('POST', '/api/me/active-org', { org_id: fixture.org_id })
    assert.equal(restored.status(), 200)
    await other.close()
  }
}

async function verifyOperatorStop(browser, fixture, origin, key) {
  assert.ok(origin, 'supply an isolated same-origin gateway pointed at the stopped replica')
  await withUser(browser, { ...fixture, app_url: origin }, 'manager', async ({ page, api }) => {
    assert.equal((await effective(api, key)).reason, 'operator_stop')
    assert.equal((await api('GET', rosterPath(fixture.room_id))).status(), 404)
    if (key === rooms) {
      assert.equal((await api('GET', '/api/rooms/' + fixture.room_id)).status(), 404)
      await page.goto('/projects/' + fixture.room_id)
      await expect(page.getByRole('heading', { name: '룸을 열 수 없습니다', exact: true })).toBeVisible(timing)
    } else {
      await roomHeading(page, api, fixture.room_id)
    }
    await expect(officeLink(page)).toHaveCount(0)
    await page.goto(officePath(fixture.room_id))
    await expectDeniedOffice(page, fixture, key + ' operator stop direct entry')
  })
}

async function expectDeniedOffice(page, fixture, action) {
  await expect(page.getByRole('status').filter({
    hasText: /이 룸을 열 수 없습니다|오피스에 입장할 수 없습니다/,
  }).first(), action).toBeVisible(timing)
  await expectStaffCleared(page, fixture)
}

export async function verifySwitches(browser, fixture, { stoppedOrigin, officeStopOrigin } = {}) {
  await withUser(browser, fixture, 'manager', async (session) => {
    const { api, page } = session
    const orgPath = '/api/orgs/' + fixture.org_id + '/features'
    const room = fixture.room_id
    await enterRoom(page, fixture)
    await waitForOffice(page, fixture)
    await whileDisabled(api, orgPath, office, async () => {
      await expectDeniedOffice(page, fixture, 'Office disabled with existing scene open')
      assert.equal((await api('GET', rosterPath(room))).status(), 404)
      await roomHeading(page, api, room)
      await expect(officeLink(page)).toHaveCount(0)
      await page.goto(officePath(room))
      await expectDeniedOffice(page, fixture, 'Office disabled direct entry')
    })
    await whileDisabled(api, orgPath, rooms, async () => {
      assert.equal((await effective(api, office)).value, true)
      const response = await api('GET', rosterPath(room))
      assert.equal(response.status(), 200)
      const roster = await response.json()
      assert.equal(roster.read_only, true)
      assert.ok(roster.appearances.length)
      assert.ok(roster.appearances.every((row) => row.can_edit === false))
      await enterRoom(page, fixture)
      await waitForOffice(page, fixture)
      await expect(page.getByText('몰디 오피스 · 읽기 전용', { exact: true })).toBeVisible(timing)
      const name = fixture.agent_names[fixture.agent_ids[0]]
      await staff(page, name).click()
      const panel = page.getByRole('region', { name: name + ' 업무', exact: true })
      await expect(panel).toBeVisible(timing)
      await expect(panel.getByRole('button', { name: '몰디 꾸미기', exact: true })).toHaveCount(0)
      const existing = await api('GET', '/api/rooms/' + room)
      assert.equal(existing.status(), 200)
      const write = await api('PATCH', '/api/rooms/' + room, { response_mode: (await existing.json()).response_mode })
      assert.equal(write.status(), 403)
      assert.equal((await write.json()).error.code, 'ROOM_READ_ONLY')
    })
    await verifyOrgChange(session, fixture)
  })
  await verifyOperatorStop(browser, fixture, stoppedOrigin, rooms)
  if (officeStopOrigin) await verifyOperatorStop(browser, fixture, officeStopOrigin, office)
  return {
    officeDisabled: true, roomsRetainedRead: 200, roomsRetainedWrite: 403,
    roomsOperatorStop: { projects: 404, office: 404 },
    ...(officeStopOrigin && { officeOperatorStop: { projects: 200, office: 404 } }),
    crossTabOrgHome: true, settingsRestored: true,
  }
}

export async function verifyRevocation(browser, fixture) {
  return withUser(browser, fixture, 'manager', async (owner) =>
    withUser(browser, fixture, 'requester', async ({ api, page }) => {
      const room = fixture.room_id
      const path = '/api/resources/room/' + room + '/grants'
      const grants = await owner.api('GET', path)
      assert.equal(grants.status(), 200)
      const found = (await grants.json()).items.filter((row) =>
        row.principal.type === 'user' && row.principal.id === fixture.accounts.requester.id)
      assert.equal(found.length, 1)
      const [grant] = found
      assert.equal(grant.level, 'member')
      await enterRoom(page, fixture)
      await waitForOffice(page, fixture)
      const assignee = fixture.agent_names[fixture.scripted_recipient_agent_id]
      await staff(page, assignee).click()
      const panel = page.getByRole('region', { name: assignee + ' 업무', exact: true })
      await expect(panel.getByRole('link', { name: fixture.label, exact: true })).toBeVisible(timing)
      try {
        const revoked = await owner.api('DELETE', '/api/grants/' + grant.grant_id)
        assert.equal(revoked.status(), 204)
        await expect.poll(async () => (await api('GET', rosterPath(room))).status(), timing).toBe(404)
        await expectDeniedOffice(page, fixture, 'Room membership revoked with open assignment panel')
        await expect(panel).toHaveCount(0)
        await expect(page.getByText(fixture.label, { exact: true })).toHaveCount(0)
        assert.equal((await api('GET', rosterPath(fixture.sibling_room_id))).status(), 200)
        await page.goto('/projects/' + room)
        await expect(page.getByRole('heading', { name: '룸을 열 수 없습니다', exact: true })).toBeVisible(timing)
        await expect(officeLink(page)).toHaveCount(0)
      } finally {
        const restored = await owner.api('POST', path, {
          principal: grant.principal, level: grant.level,
          expires_at: grant.expires_at, confirm_delegation: false,
        })
        assert.ok([200, 201].includes(restored.status()))
      }
      await expect.poll(async () => (await api('GET', rosterPath(room))).status(), timing).toBe(200)
      return { revokedVisibleRoom: 404, staleLabelsCleared: true, siblingStillVisible: 200, grantRestored: true }
    }))
}
