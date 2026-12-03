import assert from 'node:assert/strict'
import { browserSession, openRoom, roomRegion, roomRow } from './timeline_browser_session.mjs'

export async function membership({ browser, state, requester, manager, send, expect, snapshot }) {
  const stranger = await browserSession(browser, state, state.outsider, state.api_url, {
    width: 1280, height: 900,
  })
  const api = '/api/rooms/' + state.room_id + '/snapshot'
  const identity = state.outsider.id
  const avatar = '/api/rooms/' + state.room_id + '/authors/user/' + identity + '/avatar'
  const ownerApi = manager.context.request
  try {
    assert.equal((await stranger.context.request.get(stranger.base + api)).status(), 404)
    const before = await snapshot(manager)
    assert.ok(!before.participants.some((entry) => entry.id === identity))
    const response = await ownerApi.post(manager.base + '/api/resources/room/' + state.room_id + '/grants', {
      headers: manager.headers, data: { principal: { type: 'user', id: identity }, level: 'member' },
    })
    assert.equal(response.status(), 201)
    const grant = await response.json()
    assert.equal(grant.projection_status, 'confirmed')
    await openRoom(stranger, state.room_id)
    const message = await send(stranger, '참여 중 작성한 공지입니다.')
    for (const viewer of [requester, manager]) {
      const now = await snapshot(viewer)
      assert.equal(now.participants.filter((entry) => entry.id === identity).length, 1)
      const reference = now.participants.find((entry) => entry.id === identity).avatarRef
      const projected = new URL(reference, viewer.base)
      assert.equal(projected.origin, viewer.base)
      assert.equal(projected.pathname, avatar)
      assert.ok(!projected.search || /^\?v=[0-9a-f]{16}$/.test(projected.search))
      const people = now.participants.filter((entry) => entry.kind === 'user').length
      const agents = now.participants.filter((entry) => entry.kind === 'agent').length
      await expect(viewer.page.locator('[data-room-count="user"]')).toHaveText(`사람 ${people}명`)
      await expect(viewer.page.locator('[data-room-count="agent"]')).toHaveText(`에이전트 ${agents}명`)
      const toggle = viewer.page.locator('[data-room-action="roster"]')
      await toggle.click()
      await expect(viewer.page.locator(`[data-room-participant-kind="user"][data-room-participant-id="${identity}"]`)).toBeVisible()
      await toggle.click()
      await expect(roomRow(viewer.page, message)).toHaveAttribute('data-moldy-author-id', identity)
      const image = roomRow(viewer.page, message).locator('img')
      await image.scrollIntoViewIfNeeded()
      await expect.poll(() => image.evaluate((el) => el.complete && el.naturalWidth > 0)).toBe(true)
      assert.equal(new URL(await image.getAttribute('src')).pathname, avatar)
    }
    const removed = await ownerApi.delete(manager.base + '/api/grants/' + grant.grant_id, {
      headers: manager.headers,
    })
    assert.equal(removed.status(), 204)
    await expect(roomRegion(stranger.page)).toHaveCount(0, { timeout: 45_000 })
    assert.equal((await stranger.context.request.get(stranger.base + api)).status(), 404)
    for (const viewer of [manager, requester]) {
      const latest = await snapshot(viewer)
      assert.ok(!JSON.stringify(latest).includes(identity), 'An unauthorized author reference survived in a snapshot')
      assert.equal(latest.participants.length, before.participants.length)
      const row = roomRow(viewer.page, message)
      await expect(row).toHaveAttribute('data-moldy-author-kind', 'anonymous', { timeout: 45_000 })
      assert.equal(await row.getAttribute('data-moldy-author-id'), null)
      await expect(row).not.toContainText(state.outsider.name)
      assert.equal((await viewer.context.request.get(viewer.base + avatar)).status(), 404)
      const people = latest.participants.filter((entry) => entry.kind === 'user').length
      await expect(viewer.page.locator('[data-room-count="user"]')).toHaveText(`사람 ${people}명`)
      const photoRequests = []
      const watch = (request) => {
        if (request.resourceType() === 'image') photoRequests.push(request.url())
      }
      viewer.page.on('request', watch)
      try {
        await viewer.page.reload({ waitUntil: 'domcontentloaded' })
        await expect(row).toHaveAttribute('data-moldy-author-kind', 'anonymous', { timeout: 45_000 })
        assert.ok(!(await row.evaluate((element) => element.outerHTML)).includes(identity))
        await expect(row.locator('[data-room-participant-id]')).toHaveCount(0)
        assert.ok(!photoRequests.some((url) => url.includes(identity)))
      } finally {
        viewer.page.off('request', watch)
      }
    }
    const invitedAgain = await ownerApi.post(manager.base + '/api/resources/room/' + state.room_id + '/grants', {
      headers: manager.headers, data: { principal: { type: 'user', id: identity }, level: 'member' },
    })
    assert.equal(invitedAgain.status(), 201)
    assert.equal((await invitedAgain.json()).projection_status, 'confirmed')
    await openRoom(stranger, state.room_id)
    const fresh = await send(stranger, '다시 참여한 뒤 작성한 공지입니다.')
    for (const actor of [requester, manager, stranger]) {
      const historical = roomRow(actor.page, message)
      await expect(historical).toHaveAttribute('data-moldy-author-kind', 'anonymous')
      await expect(historical).toContainText('참여 중 작성한 공지입니다.')
      assert.equal(await historical.getAttribute('data-moldy-author-id'), null)
      await expect(historical).not.toContainText(state.outsider.name)
      await expect(historical.locator('img,[data-room-action="edit"],[data-room-action="delete"]')).toHaveCount(0)
      const current = roomRow(actor.page, fresh)
      await expect(current).toHaveAttribute('data-moldy-author-id', identity)
      await expect(current).toHaveAttribute('data-room-side', actor === stranger ? 'self' : 'other')
    }
    return { joined: 1, revoked: 1, rejoined: 1, retainedAnonymousRows: 1, formerMemberStatus: 404 }
  } finally {
    await stranger.wire.close()
    await stranger.context.close()
  }
}
