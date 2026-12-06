import assert from 'node:assert/strict'
import { setTimeout as delay } from 'node:timers/promises'
import { enterRoom, expect, waitForOffice, withUser } from './office_live_probe.mjs'
import { installStreamControl } from './office_live_stream.mjs'

const timing = { timeout: 45_000 }
const maxReadersPerAccount = 8 // RoomTimelineHub.max_per_user

// Hold up to eight ordinary subscriptions under the dedicated local test account.
// These are independent HTTP clients so Chromium's per-origin socket limit is immaterial.
async function holdReader(url, cookie, signal) {
  const opening = new AbortController()
  const timeout = setTimeout(() => opening.abort(), 15_000)
  try {
    const response = await fetch(url, {
      headers: { accept: 'text/event-stream', cookie },
      signal: AbortSignal.any([opening.signal, signal]),
      redirect: 'error',
    })
    if (response.status === 429) {
      const body = await response.json()
      assert.equal(body.detail?.code ?? body.error?.code, 'ROOM_READ_BUSY')
      const wait = Number(response.headers.get('retry-after'))
      assert.ok(wait > 0 && Number.isInteger(wait))
      return { retryMs: wait * 1000 }
    }
    assert.equal(response.status, 200, 'Could not open an authorized fixture subscription')
    assert.match(response.headers.get('content-type') || '', /^text\/event-stream\b/)
    return { response }
  } finally {
    clearTimeout(timeout)
  }
}

export async function verifyQuota(browser, fixture, options = {}) {
  const origin = new URL(options.baseURL || fixture.app_url)
  assert.equal(origin.protocol, 'http:')
  assert.ok(['127.0.0.1', 'localhost', '[::1]'].includes(origin.hostname), 'Local acceptance only')

  return withUser(browser, fixture, 'requester', async ({ context, page, api }) => {
    const streamPath = '/api/rooms/' + fixture.room_id + '/ag-ui'
    const isStream = request => {
      const url = new URL(request.url())
      return request.method() === 'GET' && url.origin === origin.origin && url.pathname === streamPath
    }
    const stream = await installStreamControl(page, fixture.room_id)
    const leases = new AbortController()
    const subscriptions = []
    let snapshotReopens = 0
    const countSnapshot = request => {
      if (new URL(request.url()).pathname === '/api/rooms/' + fixture.room_id + '/snapshot') snapshotReopens++
    }
    try {
      await enterRoom(page, fixture)
      await stream.waitConnected()
      await waitForOffice(page, fixture)
      const work = page.getByRole('link', { name: fixture.label, exact: true })
      await expect(work).toBeVisible(timing)
      const canvas = page.locator('canvas[data-office-courier-deliveries]')
      await expect(canvas).toHaveAttribute('data-office-courier-deliveries', '0', timing)

      // Pin the membership, cursor and cookie to the same ordinary account as the UI.
      const snapshot = await api('GET', '/api/rooms/' + fixture.room_id + '/snapshot')
      assert.equal(snapshot.status(), 200)
      const { cursor } = await snapshot.json()
      assert.ok(cursor)
      const observation = new URL(streamPath, origin)
      observation.searchParams.set('after', cursor)
      const cookies = await context.cookies(observation.href)
      assert.ok(cookies.some(item => item.name === 'moldy_at'))
      const cookie = cookies.map(item => item.name + '=' + item.value).join('; ')

      page.on('request', countSnapshot)
      await stream.cut({ hold: true })
      const reconnect = page.getByRole('status').filter({ hasText: '룸에 다시 연결하는 중입니다.' })
      await expect(reconnect).toBeVisible(timing)
      let refused = 0
      while (subscriptions.length < maxReadersPerAccount) {
        const reader = await holdReader(observation, cookie, leases.signal)
        // The just-disconnected observation can still occupy its slot until its finalizer runs.
        if (reader.response) subscriptions.push(reader.response)
        else {
          assert.ok(++refused <= 12, 'The dedicated account retained another active subscription')
          await delay(reader.retryMs)
        }
      }
      const denied = page.waitForResponse(response =>
        isStream(response.request()) && response.status() === 429, timing)
      await stream.release()
      const response = await denied
      const retrySeconds = Number(await response.headerValue('retry-after'))
      assert.ok(Number.isFinite(retrySeconds) && retrySeconds > 0)
      const serverTiming = response.request().timing()
      assert.ok(serverTiming.responseStart >= 0)
      const retry = page.waitForRequest(isStream, timing)
      await expect(reconnect).toBeVisible(timing)
      for (const id of fixture.agent_ids) {
        await expect(page.locator(`[data-office-roster-id="${id}"]`)).toBeVisible(timing)
      }
      await expect(page.getByText(fixture.label, { exact: true })).toBeVisible(timing)
      await expect(canvas).toHaveAttribute('data-office-courier-deliveries', '0', timing)
      const healthy = page.waitForResponse(result => isStream(result.request()) && result.status() === 200, timing)
      leases.abort()
      const next = await retry
      const renewed = await healthy
      const retryDelayMs = next.timing().startTime - serverTiming.startTime - serverTiming.responseStart
      assert.ok(retryDelayMs >= retrySeconds * 1000,
        `Retried after ${retryDelayMs.toFixed(1)}ms; server requested ${retrySeconds}s`)
      assert.match(await renewed.headerValue('content-type') || '', /^text\/event-stream\b/)
      await expect(reconnect).toHaveCount(0, timing)
      await expect(work).toBeVisible(timing)
      await expect(canvas).toHaveAttribute('data-office-courier-deliveries', '0', timing)
      assert.equal(snapshotReopens, 0, 'A 429 must retain the confirmed cursor')
      return { source: 'local live backend', concurrentReaders: subscriptions.length, status: 429,
        retryAfterSeconds: retrySeconds, retryDelayMs: Math.round(retryDelayMs),
        confirmedStaff: fixture.agent_ids.length, retainedWorkLabel: true, snapshotReopens,
        recovery: 200, replayedDeliveries: 0 }
    } finally {
      page.off('request', countSnapshot)
      leases.abort()
      await Promise.allSettled(subscriptions.map(response => response.body?.cancel()))
      await stream.close()
    }
  }, { baseURL: origin.origin })
}
