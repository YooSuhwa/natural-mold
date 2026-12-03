import assert from 'node:assert/strict'
import { openRoom, roomPath, roomRegion, roomRow } from './timeline_browser_session.mjs'

const timing = { timeout: 45_000 }
const selectRoom = (page, id) => page.locator(`a[data-room-link][href="${roomPath(id)}"]`).first().click()

// The room opens from its authorized history page; hold that response across navigation.
async function holdSnapshot(page, roomId, expect, inspect) {
  const release = Promise.withResolvers()
  const finished = Promise.withResolvers()
  const path = '/api/rooms/' + roomId + '/history'
  let captured = false
  let failure
  const pattern = (url) => url.pathname === path && !url.searchParams.has('read_evidence') && !url.searchParams.has('thread')
  const delay = async (route) => {
    try {
      const response = await route.fetch()
      assert.equal(response.status(), 200)
      inspect(JSON.stringify(await response.json()))
      captured = true
      await release.promise
      if (!route.request().failure()) {
        await route.fulfill({ response }).catch((error) => {
          if (!/already handled|aborted|canceled|Invalid InterceptionId/i.test(String(error))) throw error
        })
      }
    } catch (error) {
      failure = error
    } finally {
      finished.resolve()
    }
  }
  await page.route(pattern, delay, { times: 1 })
  return {
    ready: async () => {
      await expect.poll(() => captured || Boolean(failure), timing).toBe(true)
      assert.ifError(failure)
    },
    release: async () => {
      release.resolve()
      if (captured) await finished.promise
      await page.unroute(pattern, delay)
      assert.ifError(failure)
    },
  }
}

export async function staleSnapshot({ requester, manager, state, marker, send, expect }) {
  const { page } = requester
  const room = state.room_id
  const sibling = state.sibling_id
  await openRoom(manager, sibling)
  const siblingMessage = await send(manager, '다른 룸에만 보이는 공지')
  await openRoom(requester, sibling)
  await expect(roomRow(page, siblingMessage)).toBeVisible(timing)

  const first = await holdSnapshot(page, room, expect, (value) => assert.ok(value.includes(marker)))
  try {
    await selectRoom(page, room)
    await first.ready()
    const began = Date.now()
    await selectRoom(page, sibling)
    await expect(roomRow(page, siblingMessage)).toBeVisible(timing)
    await page.waitForTimeout(Math.max(0, 3000 - (Date.now() - began)))
  } finally {
    await first.release()
  }
  await expect(page).toHaveURL(new RegExp(roomPath(sibling) + '$'))
  await expect(roomRow(page, siblingMessage)).toBeVisible(timing)
  await expect(roomRegion(page)).not.toContainText(marker)

  const fresh = '새 탐색에서 받은 배포 일정'
  await openRoom(manager, room)
  const second = await holdSnapshot(page, room, expect, (value) => {
    assert.ok(value.includes(marker))
    assert.ok(!value.includes(fresh))
  })
  let id
  try {
    await selectRoom(page, room)
    await second.ready()
    id = await send(manager, fresh)
    await selectRoom(page, sibling)
    await expect(roomRow(page, siblingMessage)).toBeVisible(timing)
    await selectRoom(page, room)
    await expect(roomRow(page, id)).toBeVisible(timing)
  } finally {
    await second.release()
  }
  await expect(page).toHaveURL(new RegExp(roomPath(room) + '$'))
  await expect(roomRow(page, id)).toHaveCount(1)
  await expect(roomRegion(page)).not.toContainText('다른 룸에만 보이는 공지')
  return { delayedRealSnapshots: 2, foreignRows: 0, obsoleteSameRoomSnapshotDiscarded: true }
}
