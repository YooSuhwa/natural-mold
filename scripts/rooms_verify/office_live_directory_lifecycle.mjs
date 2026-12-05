import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { join } from 'node:path'
import { expect, withUser } from './office_live_probe.mjs'

const timing = { timeout: 45_000 }
const noAgents = '이 룸에 추가한 에이전트가 없습니다.'
const archived = /보관된 룸/
const denied = '이 룸을 열 수 없습니다.'

async function grantMember(owner, requesterId, roomId) {
  const response = await owner.api('POST', '/api/resources/room/' + roomId + '/grants', {
    principal: { type: 'user', id: requesterId }, level: 'member', confirm_delegation: false,
  })
  assert.equal(response.status(), 201, 'Grant requester membership in the new room')
  assert.equal((await response.json()).projection_status, 'confirmed')
}

async function confirmAction(page, { button, title, confirm, method, endpoint, status }) {
  await page.getByRole('button', { name: button, exact: true }).click({ timeout: timing.timeout })
  const dialog = page.getByRole('alertdialog', { name: title, exact: true })
  const [response] = await Promise.all([
    page.waitForResponse(response =>
      new URL(response.url()).pathname === endpoint && response.request().method() === method),
    dialog.getByRole('button', { name: confirm, exact: true }).click(),
  ])
  assert.equal(response.status(), status, 'Rooms must accept the confirmed action')
}

async function checkDirectory(page, roomId, visible) {
  await page.goto('/office/rooms')
  const status = page.getByRole('heading', { name: '룸 목록', exact: true })
  await expect(status).toBeVisible(timing)
  // A seeded active room guarantees that the authenticated directory is fully loaded.
  await expect(page.locator('ul.office-room-list li').first()).toBeVisible(timing)
  const link = page.locator('a[href="/office/rooms/' + roomId + '"]')
  if (visible) await expect(link).toBeVisible(timing)
  else await expect(link).toHaveCount(0)
}

export async function runDirectoryLifecycle(browser, fixture, output) {
  const { archive_target, delete_target } = fixture.room_ids
  assert.ok(archive_target && delete_target && archive_target !== delete_target, 'Dedicated lifecycle fixture required')
  return withUser(browser, fixture, 'manager', owner =>
    withUser(browser, fixture, 'requester', async member => {
      const created = await owner.api('POST', '/api/rooms', { request_id: randomUUID() })
      assert.equal(created.status(), 201, 'Create an isolated room for this run')
      const fresh = await created.json()
      assert.match(fresh.id, /^[\da-f]{8}(?:-[\da-f]+){4}$/i)
      assert.ok(!Object.values(fixture.room_ids).includes(fresh.id), 'Test owns only its newly created room')
      const endpoint = '/api/rooms/' + fresh.id
      const office = '/office/rooms/' + fresh.id + '?view=list'
      let deleted = false
      try {
        assert.equal(fresh.projection_status, 'confirmed')
        assert.equal(fresh.owner_user_id, fixture.accounts.manager.id)
        await grantMember(owner, fixture.accounts.requester.id, fresh.id)
        const manager = await owner.context.newPage()
        const list = await member.context.newPage()
        await checkDirectory(list, fresh.id, true)
        const readers = [owner, member]
        for (const reader of readers) {
          await reader.page.goto(office)
          await expect(reader.page.getByText(noAgents, { exact: true })).toBeVisible(timing)
          await expect(reader.page.getByText(archived)).toHaveCount(0)
        }

        const welcome = manager.getByRole('dialog', { name: 'Moldy에 오신 것을 환영합니다', exact: true })
        await manager.addLocatorHandler(welcome, () => welcome.getByRole('button', { name: '나중에', exact: true }).click())
        await manager.goto('/projects/' + fresh.id)
        await confirmAction(manager, {
          button: '룸 보관', title: '룸을 보관할까요?', confirm: '보관', method: 'POST',
          endpoint: endpoint + '/archive', status: 200,
        })
        for (const reader of readers) {
          const result = await reader.api('GET', endpoint + '/office-roster')
          assert.equal(result.status(), 200)
          assert.equal((await result.json()).read_only, true)
          await reader.page.bringToFront()
          await expect(reader.page.getByText(archived)).toBeVisible(timing)
          await expect(reader.page.getByText(noAgents, { exact: true })).toBeVisible(timing)
        }
        await checkDirectory(list, fresh.id, false)
        await list.goto(office)
        await expect(list.getByText(archived)).toBeVisible(timing)
        await list.screenshot({ path: join(output, 'office-directory-archived.png') })

        await expect(manager.getByRole('button', { name: '룸 복원', exact: true })).toBeVisible(timing)
        await confirmAction(manager, {
          button: '룸 삭제', title: '룸을 삭제할까요?', confirm: '삭제', method: 'DELETE', endpoint, status: 204,
        })
        deleted = true
        for (const reader of readers) {
          assert.equal((await reader.api('GET', endpoint)).status(), 404)
          await reader.page.bringToFront()
          await expect(reader.page.getByText(denied, { exact: true })).toBeVisible(timing)
          await expect(reader.page.getByText(noAgents, { exact: true })).toHaveCount(0)
          await expect(reader.page.getByText(archived)).toHaveCount(0)
        }
        await list.goto(office)
        await expect(list.getByText(denied, { exact: true })).toBeVisible(timing)
        await list.getByRole('link', { name: '룸 목록', exact: true }).click()
        await expect(list).toHaveURL(new URL('/office/rooms', fixture.app_url).href)
        await expect(list.locator('ul.office-room-list li').first()).toBeVisible(timing)
        await expect(list.locator('a[href="/office/rooms/' + fresh.id + '"]')).toHaveCount(0)
        return { created: 201, archive: 200, readOnlyRoles: ['manager', 'requester'], activeListExcludesArchive: true,
          archivedDirectRead: 200, deletion: 204, removedFromOpenViews: 2, deletedDirectRead: 404, returnedToDirectory: true }
      } finally {
        if (!deleted) {
          const cleanup = await owner.api('DELETE', endpoint)
          assert.ok([204, 404].includes(cleanup.status()), 'Remove this run’s temporary room')
        }
      }
    }),
  )
}
