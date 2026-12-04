import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import path from 'node:path'

import { verifyRoomManagement } from './navigation-admin.mjs'
import { verifyRoomsDrain } from './navigation-drain.mjs'
import { verifyOrganizationScope } from './navigation-org.mjs'
import { revokeMemberFromRoom } from './navigation-revoke.mjs'

const requireFrontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = requireFrontend('@playwright/test')
const timeout = 60_000
const timing = { timeout }
const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
const { app_url: appUrl, api_url: apiUrl } = state
assert.equal(state.list_count, 50)
assert.notEqual(state.owner.email, state.member.email)
assert.notEqual(state.org_id, state.other_org_id)
for (const url of [appUrl, apiUrl]) {
  assert.ok(['localhost', '127.0.0.1'].includes(new URL(url).hostname), 'expected a local acceptance stack')
}
const out = path.join(state.output_dir, 'browser')
await mkdir(out, { recursive: true })
const results = []
const record = (name, data) => results.push({ name, ...data })
let currentStep = 'owner login'

const roomPath = (room) => '/projects/' + room.id
const listLinks = (page) => page.locator('#main-content a[href^="/projects/"]')
const sidebar = (page) => page.getByRole('navigation', { name: '최근 룸', exact: true })
const sidebarRows = (page) => sidebar(page).locator('a[href^="/projects/"]')
const hrefs = (links) => links.evaluateAll((rows) => rows.map((row) => row.getAttribute('href')))
const forRoom = (locator, room) => locator.locator('a[href="' + roomPath(room) + '"]')

function responseIs(method, pathname) {
  return (response) => response.request().method() === method && new URL(response.url()).pathname === pathname
}

async function session(browser, user, viewport = { width: 1440, height: 920 }) {
  const context = await browser.newContext({ baseURL: appUrl, viewport, locale: 'ko-KR' })
  const page = await context.newPage()
  page.setDefaultTimeout(timeout)
  const welcome = page.getByRole('dialog', { name: 'Moldy에 오신 것을 환영합니다', exact: true })
  await page.addLocatorHandler(welcome, () => welcome.getByRole('button', { name: '나중에', exact: true }).click())
  const api = async (method, pathname, body, extraHeaders = {}) => {
    const url = new URL(pathname, apiUrl).href
    const cookie = (await context.cookies(url)).find((item) => item.name === 'moldy_csrf')
    const headers = method === 'GET' ? extraHeaders : { ...extraHeaders, 'X-CSRF-Token': cookie?.value || '' }
    return context.request.fetch(url, { method, headers, data: body, timeout })
  }
  await page.goto('/login')
  await page.locator('#login-email').fill(user.email)
  await page.locator('#login-password').fill(user.password)
  await Promise.all([
    page.waitForURL((url) => url.pathname === '/', timing),
    page.getByRole('button', { name: '로그인', exact: true }).click(),
  ])
  const self = await api('GET', '/api/auth/me')
  assert.equal(self.status(), 200)
  const auth = await self.json()
  assert.equal(auth.email ?? auth.user?.email, user.email)
  const shell = viewport.width < 768
    ? page.getByRole('button', { name: '사이드바 전환', exact: true })
    : page.getByTestId('organization-switcher-trigger')
  await expect(shell).toBeVisible(timing)
  const selected = await api('POST', '/api/me/active-org', { org_id: state.org_id })
  assert.equal(selected.status(), 200)
  assert.equal((await selected.json()).org_id, state.org_id)
  return { context, page, api }
}

function observeRoomTraffic(page) {
  const requests = []
  const streams = []
  const starts = new WeakMap()
  const observed = new WeakSet()
  const active = new Map()
  const revoked = new Set()
  function stream(request) {
    if (!observed.has(request)) {
      const start = starts.get(request)
      assert.ok(start, 'room stream must have a recorded request start')
      observed.add(request)
      active.set(request, start)
      streams.push(start)
    }
  }
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (!/^\/api\/rooms(?:\/|$)/.test(url.pathname)) return
    requests.push({ method: request.method(), path: url.pathname + url.search })
    starts.set(request, {
      page: new URL(page.url()).pathname,
      method: request.method(),
      path: url.pathname,
      revoked: revoked.has(url.pathname.split('/')[3]),
    })
    if (request.resourceType() === 'eventsource' || /text\/event-stream/.test(request.headers().accept || '') || url.pathname.endsWith('/ag-ui')) {
      stream(request)
    }
  })
  page.on('response', (response) => {
    const request = response.request()
    const start = starts.get(request)
    if (!start) return
    if (/text\/event-stream/.test(response.headers()['content-type'] || '')) stream(request)
    start.status = response.status()
  })
  page.on('requestfinished', (request) => active.delete(request))
  page.on('requestfailed', (request) => active.delete(request))
  return { requests, streams, revoked, active }
}

function verifyRoomStreams(traffic, hasObservationApi) {
  const streams = traffic.flatMap((item) => item.streams)
  if (!hasObservationApi) {
    assert.deepEqual(streams, [])
  } else {
    assert.ok(streams.some((item) => item.status === 200), 'opening a room must receive its observation')
    for (const item of streams) {
      const openRoom = /^\/projects\/([0-9a-f-]{36})$/.exec(item.page)
      assert.ok(openRoom, 'room observation started outside an open room: ' + JSON.stringify(item))
      assert.equal(item.path, '/api/rooms/' + openRoom[1] + '/ag-ui')
      assert.equal(item.method, 'GET')
      assert.equal(item.revoked, false, 'the revoked room view started another observation')
    }
  }
  record('room-observation-scope', { hasObservationApi, streams })
}

async function listAndSidebar({ page, api }, traffic) {
  const listing = page.waitForResponse(responseIs('GET', '/api/rooms'), timing)
  await page.goto('/projects')
  const response = await listing
  assert.equal(response.status(), 200)
  await expect(listLinks(page)).toHaveCount(state.list_count, timing)
  currentStep = 'initial recent sidebar'
  await expect(sidebarRows(page)).toHaveCount(8, timing)
  const urls = await hrefs(listLinks(page))
  const top = await hrefs(sidebarRows(page))
  assert.equal(new Set(urls).size, state.list_count)
  const apiIds = (await response.json()).items.map((item) => roomPath(item))
  assert.deepEqual(urls, apiIds)
  assert.deepEqual(top, apiIds.slice(0, 8))
  assert.deepEqual(traffic.requests.map((r) => [r.method, r.path.split('?')[0]]), [['GET', '/api/rooms']])
  assert.equal(new URL(response.url()).searchParams.get('limit'), '50')
  assert.deepEqual(traffic.streams, [])
  record('batch-room-list', { items: urls.length, recent: top.length, requests: [...traffic.requests], roomStreams: 0 })
  await page.screenshot({ path: path.join(out, '01-room-list.png') })

  await sidebarRows(page).nth(1).focus()
  await page.keyboard.press('ArrowDown')
  await expect(sidebarRows(page).nth(2)).toBeFocused(timing)
  assert.equal(new URL(page.url()).pathname, '/projects')
  await Promise.all([
    page.waitForURL((url) => url.pathname === top[2], timing),
    page.keyboard.press('Enter'),
  ])
  await expect(sidebarRows(page).nth(2)).toHaveAttribute('aria-current', 'page', timing)
  assert.equal(await sidebarRows(page).nth(2).getAttribute('href'), top[2])

  // A new public activity changes the server order while this room remains open.
  const newRoom = await api('POST', '/api/rooms', {})
  assert.equal(newRoom.status(), 201)
  const added = await newRoom.json()
  try {
    await expect(sidebarRows(page).first()).toHaveAttribute('href', roomPath(added), timing)
    assert.equal(await sidebarRows(page).nth(2).getAttribute('href'), top[2])
    await expect(sidebarRows(page).nth(2)).toHaveAttribute('aria-current', 'page', timing)
    const ranked = await api('GET', '/api/rooms?limit=8')
    assert.equal(ranked.status(), 200)
    const serverOrder = (await ranked.json()).items.map(roomPath)
    assert.equal(serverOrder.indexOf(top[2]), 3)
  } finally {
    const cleanup = await api('DELETE', '/api/rooms/' + added.id)
    assert.equal(cleanup.status(), 204)
  }
  await page.getByRole('link', { name: '모든 룸 보기', exact: true }).click()
  await expect(listLinks(page)).toHaveCount(state.list_count, timing)
  await expect(forRoom(sidebar(page), added)).toHaveCount(0, timing)
  const distant = urls.at(-1)
  assert.ok(!top.includes(distant))
  await page.locator('#main-content a[href="' + distant + '"]').click()
  await expect(sidebarRows(page)).toHaveCount(8, timing)
  await expect(sidebarRows(page).last()).toHaveAttribute('href', distant, timing)
  await expect(sidebarRows(page).last()).toHaveAttribute('aria-current', 'page', timing)
  assert.deepEqual((await hrefs(sidebarRows(page))).slice(0, 7), top.slice(0, 7))
  record('keyboard-and-pinned-room', { preservedIndex: 2, changedServerIndex: 3, outsideTopEightIndex: 7, recentRowCount: 8 })
}

async function mobileNavigation(browser, sessions, hasObservationApi) {
  const { page, context } = await session(browser, state.member, { width: 390, height: 844 })
  const traffic = observeRoomTraffic(page)
  sessions.push(traffic)
  try {
    await page.goto('/projects')
    await expect(listLinks(page)).toHaveCount(2, timing)
    await page.getByRole('button', { name: '사이드바 전환', exact: true }).click()
    const sheet = page.getByRole('dialog', { name: '사이드바', exact: true })
    await expect(sheet).toBeVisible(timing)
    const link = forRoom(sheet, state.rooms.b)
    await expect(link).toBeVisible(timing)
    await expect.poll(() => sheet.evaluate((el) => Number(getComputedStyle(el).opacity)), timing).toBe(1)
    await page.screenshot({ path: path.join(out, '02-mobile-rooms.png'), animations: 'disabled' })
    await link.click()
    await page.waitForURL((url) => url.pathname === roomPath(state.rooms.b), timing)
    await expect(sheet).toHaveCount(0, timing)
    await expect(page.getByRole('heading', { name: state.rooms.b.name, exact: true })).toBeVisible(timing)
    if (hasObservationApi) {
      await expect.poll(() => [...traffic.active.values()].map((item) => [item.path, item.status]), timing)
        .toEqual([['/api/rooms/' + state.rooms.b.id + '/ag-ui', 200]])
    }
    await page.getByRole('button', { name: '사이드바 전환', exact: true }).click()
    await expect(forRoom(sheet, state.rooms.b)).toHaveAttribute('aria-current', 'page', timing)
    await sheet.getByRole('link', { name: '모든 룸 보기', exact: true }).click()
    await page.waitForURL((url) => url.pathname === '/projects', timing)
    await expect(sheet).toHaveCount(0, timing)
    await expect.poll(() => traffic.active.size, timing).toBe(0)
    record('mobile-navigation', { viewportWidth: 390, selectedRoomClosesSheet: true, allRoomsClosesSheet: true })
  } finally {
    await context.close()
  }
}

async function verifyVisibility(owner, member, traffic) {
  const { page } = member
  const { a, b } = state.rooms
  await page.goto('/projects')
  await expect(listLinks(page)).toHaveCount(2, timing)
  assert.deepEqual((await hrefs(listLinks(page))).sort(), [roomPath(a), roomPath(b)].sort())
  await forRoom(page.locator('#main-content'), a).click()
  await expect(page.getByRole('heading', { name: a.name, exact: true })).toBeVisible(timing)
  await revokeMemberFromRoom({ owner, member, state, expect })
  await page.bringToFront()
  await expect.poll(async () => (await member.api('GET', '/api/rooms/' + a.id)).status(), timing).toBe(404)
  const unavailable = page.getByRole('heading', { name: '룸을 열 수 없습니다', exact: true })
  await expect(unavailable).toBeVisible(timing)
  traffic.revoked.add(a.id)
  await expect(forRoom(sidebar(page), a)).toHaveCount(0, timing)
  await expect(page.getByText(a.name, { exact: true })).toHaveCount(0, timing)
  const detail = page.waitForResponse(responseIs('GET', '/api/rooms/' + a.id), timing)
  await page.reload()
  assert.equal((await detail).status(), 404)
  await expect(unavailable).toBeVisible(timing)
  await expect(page.getByText(a.name, { exact: true })).toHaveCount(0, timing)

  await page.getByRole('link', { name: '룸 목록으로', exact: true }).click()
  await expect(listLinks(page)).toHaveCount(1, timing)
  await expect(listLinks(page)).toHaveAttribute('href', roomPath(b), timing)
  await expect(forRoom(sidebar(page), a)).toHaveCount(0, timing)
  const search = page.getByLabel('룸 검색', { exact: true })
  for (const [query, expected] of [[a.name, []], [b.name, [roomPath(b)]]]) {
    const [response] = await Promise.all([
      page.waitForResponse((r) => responseIs('GET', '/api/rooms')(r) && new URL(r.url()).searchParams.get('search') === query, timing),
      search.fill(query),
    ])
    assert.equal(response.status(), 200)
    assert.deepEqual((await response.json()).items.map(roomPath), expected)
    await expect(listLinks(page)).toHaveCount(expected.length, timing)
    if (expected.length === 0) await expect(page.getByText('검색 결과가 없습니다.', { exact: true })).toBeVisible(timing)
  }
  await listLinks(page).click()
  await expect(page.getByRole('heading', { name: b.name, exact: true })).toBeVisible(timing)
  assert.equal((await member.api('GET', '/api/rooms/' + b.id)).status(), 200)
  await page.screenshot({ path: path.join(out, '03-member-room.png') })
  record('revoked-room-and-surviving-room', {
    before: 2, after: 1, clearedMountedView: true, revokedHttp: 404, otherRoomHttp: 200,
  })
}

const browser = await chromium.launch()
try {
  const owner = await session(browser, state.owner)
  currentStep = 'member login'
  const member = await session(browser, state.member)
  const apiSchema = await owner.api('GET', '/openapi.json')
  assert.equal(apiSchema.status(), 200)
  const hasObservationApi = Boolean((await apiSchema.json()).paths['/api/rooms/{room_id}/ag-ui']?.get)
  const traffic = observeRoomTraffic(owner.page)
  const memberTraffic = observeRoomTraffic(member.page)
  const sessions = [traffic, memberTraffic]
  currentStep = 'initial room list'
  await listAndSidebar(owner, traffic)
  currentStep = 'mobile room sidebar'
  await mobileNavigation(browser, sessions, hasObservationApi)
  currentStep = 'owner room management'
  await verifyRoomManagement({ page: owner.page, api: owner.api, expect, appUrl, record })
  currentStep = 'organization switch'
  await verifyOrganizationScope({ owner, member, state, expect, record })
  currentStep = 'member revocation'
  await verifyVisibility(owner, member, memberTraffic)
  currentStep = 'read-only rooms after disabling feature'
  await verifyRoomsDrain({ owner, member, state, expect, record })
  currentStep = 'room observation scope'
  verifyRoomStreams(sessions, hasObservationApi)
  await writeFile(path.join(out, 'navigation.json'), JSON.stringify({ status: 'pass', checks: results }, null, 2))
} catch (error) {
  const pages = []
  for (const page of browser.contexts().flatMap((context) => context.pages())) {
    pages.push({
      path: new URL(page.url()).pathname,
      headings: await page.locator('h1').allTextContents().catch(() => []),
      dialogs: await page.getByRole('dialog').locator('h2').allTextContents().catch(() => []),
      navigation: await page.locator('nav[aria-label]').evaluateAll((navs) => navs.map((nav) => ({
        label: nav.getAttribute('aria-label'), roomLinks: nav.querySelectorAll('a[data-room-link]').length,
        hidden: Boolean(nav.closest('[aria-hidden="true"], [inert]')),
      }))).catch(() => []),
    })
  }
  await writeFile(path.join(out, 'navigation.json'), JSON.stringify({ status: 'failed', currentStep, pages, checks: results }, null, 2))
  const detail = String(error?.stack || error).replaceAll(state.owner.password, '[redacted]').replaceAll(state.member.password, '[redacted]')
  throw new Error(detail)
} finally {
  await browser.close()
}
