import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import path from 'node:path'
import { expect, loginOfficeContext } from './office_live_session.mjs'

const list = '/office/rooms'
const wait = { timeout: 30_000 }
const roomPath = (id) => list + '/' + id
const roomLinks = (page) => page.getByRole('list').getByRole('link')

async function assertRoomLinks(page, rooms) {
  const links = roomLinks(page)
  await expect(links).toHaveCount(rooms.length, wait)
  for (const [id, title] of rooms) {
    const link = page.getByRole('list').getByRole('link', { name: title, exact: true })
    await expect(link).toBeVisible(wait)
    await expect(link).toHaveAttribute('href', roomPath(id))
  }
}

function readResponse(page, endpoint) {
  return page.waitForResponse(response => {
    const url = new URL(response.url())
    return url.origin === new URL(page.url()).origin && url.pathname === endpoint && response.request().method() === 'GET'
  }, wait)
}

async function openUnavailable(page, id, hiddenTitle) {
  const detail = readResponse(page, '/api/rooms/' + id)
  await page.goto(roomPath(id))
  assert.equal((await detail).status(), 404)
  await expect(page.getByRole('status')).toHaveText('이 룸을 열 수 없습니다.', wait)
  await expect(page.getByText(hiddenTitle, { exact: true })).toHaveCount(0)
  return page.getByRole('link', { name: '룸 목록', exact: true })
}

async function checkHomeRole(browser, fixture, role, output) {
  const context = await loginOfficeContext(browser, fixture, role, { reducedMotion: 'reduce' })
  try {
    const page = await context.newPage()
    const ids = fixture.room_ids
    const names = fixture.room_names
    const response = await context.request.get('/api/rooms?limit=20')
    assert.equal(response.status(), 200)
    const {items, has_more} = await response.json()
    const expectedKeys = { manager: ['regular','empty','overflow'], requester: ['regular'], outsider: [] }[role]
    assert.equal(has_more, false)
    assert.deepEqual(items.map(room => room.id).sort(), expectedKeys.map(key => ids[key]).sort())
    await page.goto('/office/')

    if (role === 'manager') {
      await expect(page).toHaveURL(new URL(list, fixture.app_url).href, wait)
      await assertRoomLinks(page, expectedKeys.map(key => [ids[key], names[key]]))
      await page.screenshot({ path: path.join(output, 'office-directory-three.png') })
      const search = page.getByRole('searchbox', { name: '룸 이름 검색' })
      await search.fill(names.empty)
      const [matches] = await Promise.all([
        page.waitForResponse(response => {
          const url = new URL(response.url())
          return url.pathname === '/api/rooms' && url.searchParams.get('search') === names.empty
        }, wait),
        page.getByRole('button', { name: '검색', exact: true }).click(),
      ])
      assert.equal(matches.status(), 200)
      assert.deepEqual((await matches.json()).items.map(room => room.id), [ids.empty])
      await assertRoomLinks(page, [[ids.empty, names.empty]])
      assert.equal(new URL(page.url()).searchParams.get('q'), names.empty)
      const filteredUrl = page.url()
      await page.getByRole('link', { name: names.empty, exact: true }).click()
      await expect(page.getByRole('heading', { name: names.empty, exact: true })).toBeVisible(wait)
      await page.goBack()
      await expect(page).toHaveURL(filteredUrl, wait)
      await assertRoomLinks(page, [[ids.empty, names.empty]])
      await expect(search).toHaveValue(names.empty)

      const roster = readResponse(page, '/api/rooms/' + ids.archived + '/office-roster')
      await page.goto(roomPath(ids.archived))
      const result = await roster
      assert.equal(result.status(), 200)
      assert.equal((await result.json()).read_only, true)
      await expect(page.getByRole('heading', { name: names.archived, exact: true })).toBeVisible(wait)
      await expect(page.getByText(/보관된 룸/)).toBeVisible(wait)
      await (await openUnavailable(page, ids.deleted, names.deleted)).click()
      await assertRoomLinks(page, expectedKeys.map(key => [ids[key], names[key]]))
    } else if (role === 'requester') {
      await expect(page).toHaveURL(new URL(roomPath(ids.regular), fixture.app_url).href, wait)
      await expect(page.getByRole('heading', { name: names.regular, exact: true })).toBeVisible(wait)
      await page.getByRole('link', { name: '룸 바꾸기', exact: true }).click()
      await expect(page).toHaveURL(new URL(list, fixture.app_url).href, wait)
      await assertRoomLinks(page, [[ids.regular, names.regular]])
    } else {
      await expect(page.getByRole('heading', { name: '입장할 룸이 없습니다' })).toBeVisible(wait)
      await page.screenshot({ path: path.join(output, 'office-directory-empty.png') })
      await (await openUnavailable(page, ids.regular, names.regular)).click()
      await expect(page.getByRole('heading', { name: '입장할 룸이 없습니다' })).toBeVisible(wait)
      await expect(roomLinks(page)).toHaveCount(0)
    }
    return items.length
  } finally {
    await context.close()
  }
}

export async function runOfficeLiveDirectory(browser, { home, lifecycle }, output) {
  assert.notEqual(home.org_id, lifecycle.org_id, 'Use independent home and lifecycle organizations')
  await mkdir(output, { recursive: true })
  const counts = {}
  for (const role of ['manager', 'requester', 'outsider'])
    counts[role] = await checkHomeRole(browser, home, role, output)
  const { runDirectoryLifecycle } = await import('./office_live_directory_lifecycle.mjs')
  return {
    counts,
    searchBackRestored: true,
    archivedDirectReadOnly: true,
    deletedDirectStatus: 404,
    lifecycle: await runDirectoryLifecycle(browser, lifecycle, output),
  }
}
