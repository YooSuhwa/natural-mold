import assert from 'node:assert/strict'
import { access, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { verifyRevocation, verifySwitches } from './office_live_authority.mjs'
import { enterRoom, expect, expectStaffCleared, waitForOffice, withUser } from './office_live_probe.mjs'
import { verifyQuota } from './office_live_quota.mjs'
import { verifySessions } from './office_live_sessions.mjs'
import { installStreamControl } from './office_live_stream.mjs'

export { verifyQuota, verifyRevocation, verifySessions, verifySwitches }
const timing = { timeout: 50_000 }
const scene = page => page.locator('canvas[data-office-courier-deliveries]')
const deliveries = page => scene(page).getAttribute('data-office-courier-deliveries')
const reconnecting = page => page.getByRole('status').filter({ hasText: '다시 연결' }).first()

async function faultSignal(folder, signal) {
  assert.ok(path.isAbsolute(folder), 'The authority control directory must be local')
  await writeFile(path.join(folder, signal + '.request'), '', { mode: 0o600, flag: 'wx' })
  await expect.poll(async () => {
    try { await access(path.join(folder, signal + '.ready')); return true }
    catch (error) { if (error.code === 'ENOENT') return false; throw error }
  }, timing).toBe(true)
}

function recordReadAttempts(page, room) {
  const base = '/api/rooms/' + room
  const events = []
  const request = req => {
    const endpoint = new URL(req.url()).pathname
    if (endpoint === base + '/ag-ui' || endpoint === base + '/snapshot') events.push({ endpoint, at: performance.now() })
  }
  page.on('request', request)
  return { events, close: () => page.off('request', request) }
}

// This scenario requires the gateway backed by an isolated, faultable authorization service.
// The frontend and gateway stay online while their real protected reads return 503.
export async function verifyUnavailable(browser, fixture, options = {}) {
  const candidate = { ...fixture, app_url: options.faultOrigin || fixture.app_url }
  assert.ok(options.authorityControl, 'The isolated authority fault control is required')
  return withUser(browser, candidate, 'requester', async ({ page }) => {
    const stream = await installStreamControl(page, fixture.room_id)
    const attempts = recordReadAttempts(page, fixture.room_id)
    try {
      await enterRoom(page, fixture)
      await waitForOffice(page, fixture)
      await stream.waitConnected()
      await expect(page.getByRole('link', { name: fixture.label, exact: true })).toBeVisible(timing)
      await expect(page.locator('[data-office-agent-id]:visible').first()).toBeVisible(timing)
      await page.locator(`[data-office-roster-id="${fixture.scripted_recipient_agent_id}"]`).click()
      await expect(page.locator('[data-office-panel-title]')).toBeVisible(timing)
      await expect(page.getByRole('link', { name: fixture.label, exact: true })).toBeVisible(timing)
      assert.equal(await deliveries(page), '0')
      await stream.cut({ hold: true })
      const path = '/api/rooms/' + fixture.room_id + '/ag-ui'
      let failedAt, retryDelay, outageMs, failedDetails = 0
      const trackDetail = response => {
        if (new URL(response.url()).pathname === '/api/rooms/' + fixture.room_id && response.status() === 503) failedDetails++
      }
      page.on('response', trackDetail)
      try {
        await faultSignal(options.authorityControl, 'pause')
        const outageBegan = performance.now()
        const failed = page.waitForResponse(response => new URL(response.url()).pathname === path && response.status() === 503, timing)
        const [response] = await Promise.all([failed, stream.release()])
        failedAt = performance.now()
        const header = response.headers()['retry-after']
        assert.match(header || '', /^\d+$/, 'The backend must provide Retry-After')
        retryDelay = 1000 * Number(header)
        assert.ok(retryDelay > 0)
        await expect(reconnecting(page)).toBeVisible(timing)
        await expectStaffCleared(page, fixture)
        await expect(page.locator('[data-office-panel-title]')).toHaveCount(0, timing)
        await expect(scene(page)).toBeVisible(timing)
        assert.equal(await deliveries(page), '0')
        await expect.poll(() => attempts.events.filter(row => row.at >= failedAt).length, timing).toBeGreaterThan(0)
        const next = attempts.events.find(row => row.at >= failedAt)
        assert.ok(next.at - failedAt >= retryDelay - 80, 'Retried the protected stream or snapshot before Retry-After')
        // Room detail independently rechecks authorization every 15 seconds. Its failure must
        // leave the same empty office and camera available throughout a service outage.
        await expect.poll(() => failedDetails, timing).toBeGreaterThan(0)
        await new Promise(resolve => setTimeout(resolve, Math.max(0, 20_000 - (performance.now() - outageBegan))))
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
        await expectStaffCleared(page, fixture)
        await expect(scene(page)).toBeVisible({ timeout: 3_000 })
        await expect(page.locator('.real-office-view-controls button').first()).toBeVisible({ timeout: 3_000 })
        outageMs = Math.round(performance.now() - outageBegan)
      } finally {
        page.off('response', trackDetail)
        try { await stream.release() }
        finally { await faultSignal(options.authorityControl, 'resume') }
      }
      await waitForOffice(page, fixture)
      await stream.waitConnected()
      await expect(page.getByRole('link', { name: fixture.label, exact: true })).toBeVisible(timing)
      await expect(page.locator('[data-office-panel-title]')).toHaveCount(0, timing)
      assert.equal(await deliveries(page), '0', 'Recovery replayed an earlier assignment')
      return {
        fault: 'isolated-authorization-upstream',
        response: 503,
        retryAfterMs: retryDelay,
        outageMs,
        detailUnavailableDuringOutage: failedDetails > 0,
        retainedCamera: true,
        clearedEmployees: true,
        clearedSelectionAfterRecovery: true,
        restoredWork: true,
        replayedDeliveries: 0,
      }
    } finally { attempts.close(); await stream.close() }
  })
}

export async function verifyOffline(browser, fixture) {
  return withUser(browser, fixture, 'requester', async ({ context, page }) => {
    const stream = await installStreamControl(page, fixture.room_id)
    try {
      await enterRoom(page, fixture)
      await waitForOffice(page, fixture)
      await stream.waitConnected()
      await expect(page.getByRole('link', { name: fixture.label, exact: true })).toBeVisible(timing)
      const oldConnections = (await stream.state()).connections
      assert.equal(await deliveries(page), '0')
      try {
        await context.setOffline(true)
        assert.equal(await page.evaluate(() => navigator.onLine), false)
        // Chromium can keep a Fetch stream that predates offline emulation alive.
        // Close that receiving handle so that the browser really attempts an offline reconnect.
        if ((await stream.state()).connected) await stream.cut()
        await expect(reconnecting(page)).toBeVisible(timing)
      } finally { await context.setOffline(false) }
      await expect.poll(async () => (await stream.state()).connections, timing).toBeGreaterThan(oldConnections)
      await waitForOffice(page, fixture)
      await expect(page.getByRole('link', { name: fixture.label, exact: true })).toBeVisible(timing)
      assert.equal(await deliveries(page), '0')
      return { realBrowserOffline: true, observationReopened: true, restoredWork: true, replayedDeliveries: 0 }
    } finally { await stream.close() }
  })
}

export async function runOfficeRecovery(browser, { sessions, switches, revocation }, options = {}) {
  const offline = await verifyOffline(browser, sessions)
  const quota = await verifyQuota(browser, sessions, options)
  const unavailable = await verifyUnavailable(browser, sessions, options)
  const authentication = await verifySessions(browser, sessions, options)
  const membership = await verifyRevocation(browser, revocation)
  const features = await verifySwitches(browser, switches, options)
  return { offline, quota, unavailable, authentication, membership, features }
}
